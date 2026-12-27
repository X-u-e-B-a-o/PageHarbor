"""Build a local macOS .app and a release archive. Run from the project root."""

from __future__ import annotations

import platform
import shutil
import subprocess
import sys
import sysconfig
import tomllib
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build"
DIST = ROOT / "dist"
UI = ROOT / "pageharbor" / "ui"
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]


def run(*args):
    subprocess.run([str(arg) for arg in args], cwd=ROOT, check=True)


def icon():
    svg = (UI / "mark.svg").read_text()
    source = BUILD / "mark.svg"
    source.write_text(svg.replace('width="40" height="40"', 'width="1024" height="1024"'))
    iconset = BUILD / "PageHarbor.iconset"
    iconset.mkdir(exist_ok=True)
    base = BUILD / "mark.png"
    run("sips", "-s", "format", "png", source, "--out", base)
    for size in (16, 32, 128, 256, 512):
        for density in (1, 2):
            suffix = "@2x" if density == 2 else ""
            name = f"icon_{size}x{size}{suffix}.png"
            run("sips", "-Z", size * density, base, "--out", iconset / name)
    run("iconutil", "-c", "icns", iconset)
    return BUILD / "PageHarbor.icns"


def notices():
    text = [(ROOT / "LICENSE").read_text(), "Python " + platform.python_version()]
    license_path = Path(sysconfig.get_path("stdlib")) / "LICENSE.txt"
    if license_path.exists():
        text.append(license_path.read_text())
    for package in (
        "beautifulsoup4",
        "soupsieve",
        "markdownify",
        "pillow",
        "playwright",
        "pyee",
        "greenlet",
        "protego",
        "certifi",
        "pyperclip",
        "pywebview",
        "bottle",
        "typing_extensions",
        "urllib3",
        "pyobjc-core",
        "pyobjc-framework-Cocoa",
        "pyobjc-framework-Quartz",
        "pyobjc-framework-WebKit",
        "pyobjc-framework-Security",
        "pyobjc-framework-UniformTypeIdentifiers",
        "proxy_tools",
        "pyinstaller",
    ):
        try:
            dist = metadata.distribution(package)
        except metadata.PackageNotFoundError:
            continue
        text.append(f"{package} {dist.version}")
        files = [file for file in dist.files or [] if file.stem.lower() in ("license", "copying")]
        if files:
            text.extend(file.read_text() for file in files)
        elif package == "proxy_tools":
            text.append(
                "Proxy extracted from Werkzeug. Copyright (c) 2013 by Armin Ronacher "
                "(adapted by Jonathan Tushman 2014). BSD. https://github.com/jtushman/proxy_tools"
            )
        else:
            text.append(dist.metadata.get("License") or "See upstream project")
    path = BUILD / "THIRD_PARTY_NOTICES.txt"
    path.write_text("\n\n".join(text), encoding="utf-8")
    return path


def main():
    if sys.platform != "darwin":
        raise SystemExit("This packaging script requires macOS.")
    BUILD.mkdir(exist_ok=True)
    DIST.mkdir(exist_ok=True)
    # Keep the generated .spec and the intermediate onedir build out of the release folder.
    run(
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--windowed",
        "--name",
        "PageHarbor",
        "--osx-bundle-identifier",
        "io.github.x-u-e-b-a-o.pageharbor",
        "--icon",
        icon(),
        "--specpath",
        BUILD,
        "--distpath",
        BUILD / "app",
        "--workpath",
        BUILD / "pyinstaller",
        "--paths",
        ROOT,
        "--add-data",
        f"{UI}:pageharbor/ui",
        "--add-data",
        f"{notices()}:.",
        "--add-binary",
        f"{metadata.distribution('playwright').locate_file('playwright/driver/node')}:playwright/driver",
        "--collect-data",
        "webview",
        "--exclude-module",
        "tkinter",
        "--exclude-module",
        "pytest",
        ROOT / "pageharbor" / "__main__.py",
    )
    app = BUILD / "app" / "PageHarbor.app"
    plist = app / "Contents" / "Info.plist"
    for key, value in (
        ("CFBundleShortVersionString", VERSION),
        ("CFBundleVersion", VERSION),
        ("NSDownloadsFolderUsageDescription", "将离线文档和图片保存到你选择的下载目录。"),
        ("NSDocumentsFolderUsageDescription", "将归档保存到你选择的文稿目录。"),
    ):
        run("plutil", "-replace", key, "-string", value, plist)
    run("codesign", "--force", "--sign", "-", "--timestamp=none", app)
    run("codesign", "--verify", "--deep", "--strict", app)
    dest = DIST / app.name
    if dest.exists():
        shutil.rmtree(dest)
    run("ditto", app, dest)
    archive = DIST / f"PageHarbor-{VERSION}-macOS-{platform.machine()}.zip"
    run("ditto", "-c", "-k", "--keepParent", "--sequesterRsrc", dest, archive)
    print(archive)


if __name__ == "__main__":
    main()
