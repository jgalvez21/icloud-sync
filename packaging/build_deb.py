"""Builds dist/icloud-sync_VERSION_ARCH.deb: python3 packaging/build_deb.py"""
import hashlib, shutil, subprocess, sys, tempfile, zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from icloud_sync import __version__ as VERSION
RCLONE = "1.76.1"
CHECKSUMS = {
    "amd64": "76e009a1d5d9325eeec3f9e0f6140c48f7b06a8cc66cec4d8ce8f1024ffa6c31",
    "arm64": "3eef4b7ed3f71f9d8c37ab63939caafb35f61441819bb91c53b4ce5c1181c698",
}
DEPENDS = ("python3 (>= 3.11), python3-gi, gir1.2-gtk-4.0, gir1.2-adw-1 (>= 1.6), "
           "gir1.2-secret-1, poppler-utils, gir1.2-gdkpixbuf-2.0, gnome-keyring | libsecret-1-0")

FILES = {
    "usr/bin/icloud-sync": (0o755, """#!/usr/bin/python3
import sys
sys.path.insert(0, "/usr/lib/icloud-sync")
from icloud_sync.ui.app import main
sys.exit(main())
"""),
    "usr/lib/icloud-sync/icloud-sync-service": (0o755, """#!/usr/bin/python3
import sys
sys.path.insert(0, "/usr/lib/icloud-sync")
from icloud_sync.service import main
main()
"""),
    "usr/lib/systemd/user/icloud-sync.service": (0o644, """[Unit]
Description=iCloud Sync
PartOf=graphical-session.target
After=graphical-session.target

[Service]
Type=dbus
BusName=io.github.icloudsync.Service
ExecStart=/usr/lib/icloud-sync/icloud-sync-service
Restart=on-failure
RestartSec=30
TimeoutStopSec=40

[Install]
WantedBy=graphical-session.target
"""),
    "usr/share/dbus-1/services/io.github.icloudsync.Service.service": (0o644, """[D-BUS Service]
Name=io.github.icloudsync.Service
Exec=/usr/lib/icloud-sync/icloud-sync-service
SystemdService=icloud-sync.service
"""),
    "usr/share/applications/io.github.icloudsync.App.desktop": (0o644, """[Desktop Entry]
Type=Application
Name=iCloud Sync
Comment=Browse and sync your iCloud Drive
Exec=icloud-sync
Icon=io.github.icloudsync.App
Categories=Network;FileTransfer;GTK;
StartupNotify=true
StartupWMClass=io.github.icloudsync.App
"""),
    "usr/share/doc/icloud-sync/copyright": (0o644, """This package includes an unmodified copy of rclone (https://rclone.org),
Copyright (C) 2019 by Nick Craig-Wood and the rclone authors, under the MIT license:

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
THE SOFTWARE.
"""),
    # Start at every login, for every user of this computer.
    "DEBIAN/postinst": (0o755, """#!/bin/sh
set -e
if [ "$1" = configure ]; then systemctl --global enable icloud-sync.service >/dev/null 2>&1 || true; fi
# On an update, move people who are logged in to the new version. A sync that's running carries on afterwards.
if [ "$1" = configure ] && [ -n "$2" ] && command -v deb-systemd-invoke >/dev/null; then
  deb-systemd-invoke --user daemon-reload >/dev/null 2>&1 || true
  deb-systemd-invoke --user restart icloud-sync.service >/dev/null 2>&1 || true
fi
"""),
    "DEBIAN/prerm": (0o755, """#!/bin/sh
set -e
if [ "$1" = remove ]; then systemctl --global disable icloud-sync.service >/dev/null 2>&1 || true; fi
"""),
}

def rclone(arch, cache):
    """The official build, checked against rclone's published SHA256SUMS."""
    name = f"rclone-v{RCLONE}-linux-{arch}.zip"
    archive = cache / name
    if not archive.exists():
        subprocess.check_call(["curl", "-fsSL", "-o", str(archive), f"https://downloads.rclone.org/v{RCLONE}/{name}"])
    if hashlib.sha256(archive.read_bytes()).hexdigest() != CHECKSUMS[arch]:
        archive.unlink()
        sys.exit("The rclone download doesn't match its checksum.")
    with zipfile.ZipFile(archive) as z:
        return z.read(f"rclone-v{RCLONE}-linux-{arch}/rclone")

def main():
    arch = subprocess.check_output(["dpkg", "--print-architecture"], text=True).strip()
    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        top = Path(tmp) / "pkg"
        lib = top / "usr/lib/icloud-sync"
        shutil.copytree(ROOT / "icloud_sync", lib / "icloud_sync", ignore=shutil.ignore_patterns("__pycache__"))
        (lib / "rclone").write_bytes(rclone(arch, dist))
        icon = top / "usr/share/icons/hicolor/scalable/apps/io.github.icloudsync.App.svg"
        icon.parent.mkdir(parents=True)
        shutil.copy(ROOT / "icloud_sync/ui/icons/app.svg", icon)
        for path in top.rglob("*"):
            path.chmod(0o755 if path.is_dir() or path.name == "rclone" else 0o644)
        size = sum(p.stat().st_size for p in top.rglob("*") if p.is_file()) // 1024
        control = (f"Package: icloud-sync\nVersion: {VERSION}\nArchitecture: {arch}\nMaintainer: iCloud Sync <noreply@localhost>\n"
                   f"Installed-Size: {size}\nDepends: {DEPENDS}\nSection: net\nPriority: optional\n"
                   "Description: Browse and sync iCloud Drive\n A Mac-like file browser for iCloud Drive with two-way sync\n"
                   " and reminders to renew the sign-in. Uses rclone.\n")
        for name, (mode, text) in {**FILES, "DEBIAN/control": (0o644, control)}.items():
            path = top / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            path.chmod(mode)
        for path in [top, *top.rglob("*")]:
            if path.is_dir():
                path.chmod(0o755)
        out = dist / f"icloud-sync_{VERSION}_{arch}.deb"
        subprocess.check_call(["dpkg-deb", "--root-owner-group", "-Zxz", "--build", str(top), str(out)])
    print(out.relative_to(ROOT), f"{out.stat().st_size / 1e6:.0f} MB")

if __name__ == "__main__":
    main()
