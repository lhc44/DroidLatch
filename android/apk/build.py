"""Build and sign an ARM64 APK using an installed Android SDK and Java 17."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile


SRC = Path(__file__).resolve().parent
FRP_SHA = "096ef4ab7c89ce8893713eaad644fa1b6462ac97d2ae97b5a47890e0780ba3d4"
FRP_MEMBER = "frp_0.72.0_android_arm64/frpc"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk", required=True, type=Path)
    parser.add_argument("--java", required=True, type=Path)
    parser.add_argument("--frp-archive", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--keystore", required=True, type=Path)
    parser.add_argument("--build-tools", default="35.0.0")
    parser.add_argument("--platform", default="android-36")
    parser.add_argument("--debug", action="store_true")
    args = parser.parse_args()
    if args.out.exists():
        parser.error("output exists; choose a new filename")
    with args.frp_archive.open("rb") as source:
        upstream_digest = hashlib.file_digest(source, "sha256").hexdigest()
    if upstream_digest != FRP_SHA:
        parser.error("official Android ARM64 FRP archive failed its pinned SHA-256")
    if not args.debug and (not args.keystore.is_file() or not os.environ.get("DROIDLATCH_SIGN_PASSWORD")):
        parser.error("provide an existing release keystore and DROIDLATCH_SIGN_PASSWORD or use --debug")
    env = dict(os.environ, JAVA_HOME=str(args.java.resolve()), PATH=str(args.java.resolve() / "bin") + os.pathsep + os.environ["PATH"])
    if args.debug:
        env["DROIDLATCH_SIGN_PASSWORD"] = "android"
    android = args.sdk / "platforms" / args.platform / "android.jar"
    b = args.sdk / "build-tools" / args.build_tools
    java = args.java / "bin"

    def run(directory, binary, *items):
        choices = [directory / binary, directory / (binary + ".exe"), directory / (binary + ".bat")]
        exe = next((x for x in choices if x.is_file()), None)
        if not exe:
            raise FileNotFoundError(binary)
        subprocess.run([str(exe), *(str(a) for a in items)], env=env, check=True)

    if args.debug and not args.keystore.exists():
        args.keystore.parent.mkdir(parents=True, exist_ok=True)
        run(java, "keytool", "-genkeypair", "-keystore", args.keystore, "-alias", "droidlatch", "-keyalg", "RSA",
            "-keysize", 2048, "-validity", 10000, "-dname", "CN=DroidLatch Local Debug",
            "-storepass:env", "DROIDLATCH_SIGN_PASSWORD", "-keypass:env", "DROIDLATCH_SIGN_PASSWORD")

    with tempfile.TemporaryDirectory(prefix="droidlatch-apk-") as work:
        p = Path(work)
        classes, dex = p / "classes", p / "dex"
        classes.mkdir()
        dex.mkdir()
        stub = p / "app-unsigned.apk"
        debug = ("--debug-mode",) if args.debug else ()
        run(b, "aapt2", "link", "-I", android, "--manifest", SRC / "AndroidManifest.xml", "--min-sdk-version", "30",
            "--target-sdk-version", "34", "--version-code", "2", "--version-name", "0.1.1", *debug, "-o", stub)
        run(java, "javac", "--release", "8", "-encoding", "UTF-8", "-classpath", android,
            "-d", classes, *sorted((SRC / "src").rglob("*.java")))
        with ZipFile(p / "classes.jar", "w", ZIP_DEFLATED) as jar:
            for item in classes.rglob("*.class"):
                jar.write(item, item.relative_to(classes).as_posix())
        run(b, "d8", "--min-api", "30", "--lib", android, "--output", dex, p / "classes.jar")
        with tarfile.open(args.frp_archive, "r:gz") as archive:
            member = archive.getmember(FRP_MEMBER)
            if not member.isfile() or member.size > 64 * 1024 * 1024:
                raise ValueError("unexpected FRP payload")
            with archive.extractfile(member) as f:
                binary = f.read()
        with ZipFile(stub, "a") as apk:
            for item in sorted(dex.glob("classes*.dex")):
                apk.write(item, item.name, ZIP_DEFLATED)
            apk.writestr("lib/arm64-v8a/libdroidlatch_frpc.so", binary, ZIP_STORED)
        aligned, final = p / "app-aligned.apk", p / "app.apk"
        run(b, "zipalign", "-P", "16", "-f", "4", stub, aligned)
        run(b, "apksigner", "sign", "--ks", args.keystore, "--ks-key-alias", "droidlatch",
            "--ks-pass", "env:DROIDLATCH_SIGN_PASSWORD", "--key-pass", "env:DROIDLATCH_SIGN_PASSWORD", "--out", final, aligned)
        run(b, "apksigner", "verify", "--print-certs", final)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(final, args.out)
        print(args.out.resolve())


if __name__ == "__main__":
    main()
