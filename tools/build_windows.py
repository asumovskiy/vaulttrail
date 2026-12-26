"""Build a standalone directory, exercise its Qt worker, optionally wrap it in an MSI."""

import argparse
import filecmp
import hashlib
import shutil
import subprocess
import sys
from importlib import metadata
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from uuid import NAMESPACE_URL, uuid5
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from PySide6.QtCore import QCoreApplication, QSize
from PySide6.QtGui import QImageReader

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build"
DIST = ROOT / "dist"
PAYLOAD = DIST / "VaultTrail"
WIX_URL = "https://github.com/wixtoolset/wix3/releases/download/wix3141rtm/wix314-binaries.zip"
WIX_SHA = "6ac824e1642d6f7277d0ed7ea09411a508f6116ba6fae0aa5f2c7daa2ff43d31"
LICENSES = {
    "LGPL-3.0-only.txt": "da7eabb7bafdf7d3ae5e9f223aa5bdc1eece45ac569dc21b3b037520b4464768",
    "GPL-3.0-only.txt": "8ceb4b9ee5adedde47b31e975c1d90c73ad27b6b165a1dcd80c7c545eb65b903",
}


def dependency(url, filename, digest):
    path = BUILD / filename
    data = path.read_bytes() if path.exists() else None
    if data is None:
        with urlopen(url, timeout=90) as response:
            data = response.read()
    if hashlib.sha256(data).hexdigest() != digest:
        raise SystemExit(f"Unexpected SHA-256 for {filename}")
    path.write_bytes(data)
    return path


def notices():
    licenses = PAYLOAD / "licenses"
    licenses.mkdir(exist_ok=True)
    for file, digest in LICENSES.items():
        url = "https://raw.githubusercontent.com/qt/qtbase/v6.12.1/LICENSES/" + file
        shutil.copyfile(dependency(url, file, digest), licenses / file)
    for name in (
        "cryptography",
        "zstandard",
        "fastcdc",
        "pydantic",
        "pydantic-core",
        "annotated-types",
        "typing-inspection",
        "typing-extensions",
        "click",
        "cffi",
        "pycparser",
        "colorama",
        "humanize",
        "codetiming",
        "click-default-group",
        "py-cpuinfo",
        "exceptiongroup",
    ):
        try:
            package = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            continue
        for item in package.files or ():
            if item.name.upper().startswith(("LICENSE", "COPYING", "NOTICE")):
                shutil.copyfile(package.locate_file(item), licenses / f"{name}-{item.name}")
    python_license = Path(sys.base_prefix) / "LICENSE.txt"
    if python_license.exists():
        shutil.copyfile(python_license, licenses / "Python.txt")
    qt = metadata.version("PySide6-Essentials")
    (licenses / "Qt.txt").write_text(
        f"Includes dynamically linked Qt, PySide6 and Shiboken {qt}, under LGPL-3.0-only.\n"
        "Copyright The Qt Company Ltd. and other contributors.\n"
        "You may replace the libraries with compatible versions and reverse engineer the\n"
        "application for debugging such modifications. See LGPL and GPL texts here.\n"
        f"Qt sources: https://download.qt.io/archive/qt/{qt.rsplit('.', 1)[0]}/{qt}/single/\n"
        f"Bindings: https://code.qt.io/cgit/pyside/pyside-setup.git/?h=v{qt}\n",
        encoding="utf-8",
    )


def bundle():
    BUILD.mkdir(exist_ok=True)
    assets = ROOT / "src/vaulttrail/assets"
    app = QCoreApplication([])
    reader = QImageReader(str(assets / "logo.svg"))
    reader.setScaledSize(QSize(128, 128))
    if not reader.read().save(str(BUILD / "vaulttrail.ico")):
        raise SystemExit("Cannot render the application icon")
    app.quit()
    subprocess.run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--noupx",
            "--windowed",
            "--onedir",
            "--log-level",
            "WARN",
            "--name",
            "VaultTrail",
            "--specpath",
            str(BUILD),
            "--paths",
            str(ROOT / "src"),
            "--icon",
            str(BUILD / "vaulttrail.ico"),
            "--add-data",
            f"{assets}:vaulttrail/assets",
            "--add-data",
            f"{assets.parent / 'schema.sql'}:vaulttrail",
            "--exclude-module",
            "pytest",
            "--exclude-module",
            "mypy",
            str(ROOT / "tools/windows_entry.py"),
        ],
        cwd=ROOT,
        check=True,
    )
    notices()
    subprocess.run([PAYLOAD / "VaultTrail.exe", "--self-test"], cwd=BUILD, check=True, timeout=90)
    print("Standalone app passed the recovery test:", PAYLOAD / "VaultTrail.exe")


def stable_id(path):
    return uuid5(NAMESPACE_URL, "https://github.com/asumovskiy/vaulttrail/msi/" + path.as_posix())


def check_installer(package):
    """Extract a disposable administrative image without registering an installation."""
    with TemporaryDirectory(prefix="msi-", dir=BUILD) as tmp:
        image = Path(tmp) / "image"
        subprocess.run(
            ["msiexec.exe", "/a", package, "/qn", "/norestart", f"TARGETDIR={image}"],
            timeout=120,
            check=True,
        )
        (executable,) = image.rglob("VaultTrail.exe")
        for path in PAYLOAD.rglob("*"):
            if path.is_file() and not filecmp.cmp(
                path, executable.parent / path.relative_to(PAYLOAD), shallow=False
            ):
                raise SystemExit(f"Installer payload mismatch: {path.name}")
        subprocess.run([executable, "--self-test"], cwd=tmp, check=True, timeout=90)
    print("Extracted installer passed payload comparison and recovery test")


def installer():
    version = metadata.version("vaulttrail")
    wix = BUILD / "wix314"
    with ZipFile(dependency(WIX_URL, "wix314.zip", WIX_SHA)) as archive:
        archive.extractall(wix)
    el = ET.SubElement
    root = ET.Element("Wix", xmlns="http://schemas.microsoft.com/wix/2006/wi")
    product = el(
        root,
        "Product",
        Id="*",
        Name="VaultTrail",
        Language="1033",
        Version=version,
        Manufacturer="asumovskiy",
        UpgradeCode="01379717-70BC-48BC-A2A1-F74B32F3C929",
    )
    el(product, "Package", InstallerVersion="500", Compressed="yes", InstallScope="perUser")
    el(product, "MajorUpgrade", DowngradeErrorMessage="A newer version is installed.")
    el(product, "MediaTemplate", EmbedCab="yes", CompressionLevel="high")
    el(product, "Icon", Id="VaultTrail.ico", SourceFile=str(BUILD / "vaulttrail.ico"))
    el(product, "Property", Id="ARPPRODUCTICON", Value="VaultTrail.ico")
    target = el(product, "Directory", Id="TARGETDIR", Name="SourceDir")
    local = el(target, "Directory", Id="LocalAppDataFolder")
    app = el(local, "Directory", Id="INSTALLDIR", Name="VaultTrail Desktop")
    el(target, "Directory", Id="ProgramMenuFolder")
    feature = el(product, "Feature", Id="Desktop", Title="VaultTrail", Level="1")

    def add_folder(folder, directory):
        relative = folder.relative_to(PAYLOAD)
        guid = stable_id(relative)
        key = "C" + guid.hex
        component = el(directory, "Component", Id=key, Guid=str(guid))
        el(
            component,
            "RegistryValue",
            Root="HKCU",
            Key=r"Software\VaultTrail\Components",
            Name=key,
            Value="1",
            Type="integer",
            KeyPath="yes",
        )
        el(component, "RemoveFolder", Id="R" + guid.hex, On="uninstall")
        el(feature, "ComponentRef", Id=key)
        for path in sorted(folder.iterdir()):
            name = stable_id(path.relative_to(PAYLOAD)).hex
            if path.is_dir():
                add_folder(path, el(directory, "Directory", Id="D" + name, Name=path.name))
            else:
                el(component, "File", Id="F" + name, Source=str(path), Name=path.name)
        if folder == PAYLOAD:
            el(
                component,
                "Shortcut",
                Id="StartShortcut",
                Name="VaultTrail",
                Directory="ProgramMenuFolder",
                Target="[INSTALLDIR]VaultTrail.exe",
                WorkingDirectory="INSTALLDIR",
                Icon="VaultTrail.ico",
            )

    add_folder(PAYLOAD, app)
    ET.indent(root)
    ET.ElementTree(root).write(BUILD / "app.wxs", encoding="utf-8", xml_declaration=True)
    output = DIST / f"VaultTrail-{version}-x64.msi"
    subprocess.run(
        [wix / "candle.exe", "-nologo", "-arch", "x64", "app.wxs"], cwd=BUILD, check=True
    )
    # ICE91 warns that a per-user directory cannot support a machine-wide install.
    # This package deliberately supports only the current user.
    subprocess.run(
        [wix / "light.exe", "-nologo", "-sice:ICE91", "-out", output, "app.wixobj"],
        cwd=BUILD,
        check=True,
    )
    check_installer(output)
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    output.with_suffix(".msi.sha256").write_text(f"{digest}  {output.name}\n", encoding="ascii")
    print("Per-user installation package:", output)


if __name__ == "__main__":
    if sys.platform != "win32" or sys.maxsize < 2**32:
        raise SystemExit("Run on Windows with 64-bit Python")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--msi", action="store_true", help="download and check WiX, then build the installer"
    )
    args = parser.parse_args()
    bundle()
    if args.msi:
        installer()
