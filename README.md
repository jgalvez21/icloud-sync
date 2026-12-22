# iCloud Sync

A Mac-like iCloud Drive for Linux: browse your files, keep them on your computer, and get reminded before your sign-in ends.

![The file browser](docs/screenshot.png)

- **Browse** all of iCloud Drive as icons, a list or columns, with thumbnails and Quick Look (press Space).
- **Two-way sync** of everything or one folder. If a file changes in two places, both versions are kept.
- **Sign in and renew inside the app.** Apple ends a sign-in after 30 days; you're reminded a week before.
- **Progress** in the sidebar and top bar, with speed, time left, and whether it's waiting or stuck.

## Install

You need Ubuntu 24.10 or newer (or similar, with libadwaita 1.6) on a 64-bit Intel, AMD or ARM computer.

```bash
python3 packaging/build_deb.py
sudo apt install ./dist/icloud-sync_*.deb
```

The build downloads the official rclone 1.76.1 and checks it against a fixed checksum. Then open **iCloud Sync** and sign in.
The top-bar icon needs AppIndicator support, which Ubuntu includes.

## Good to know

- This is a young project. Keep a backup of anything important.
- To move files, do it inside iCloud Sync. Dragging to or from Ubuntu's Files copies; only Ctrl+X, then Ctrl+V, moves. Dragging something out of the synced folder in Files itself can move it, which removes it from iCloud on every device.
- Editing one file on two computers within a few minutes can keep only one version. The other is in Recently Deleted on iCloud.com, or under **⋮ → Replaced and older versions**.
- A sync lists every folder in iCloud Drive, so large drives are checked less often, to go easy on Apple's servers.
- rclone doesn't support accounts with Advanced Data Protection or security keys.
- Your password and sign-in are stored encrypted, with the key in your keyring. They are sent only to Apple.

## Development

```bash
python3 tests/run_all.py              # never contacts Apple; needs rclone 1.76.1 in ~/.local/bin
python3 -m icloud_sync.ui.app --demo  # try the window with sample files
```

## Sponsor

If iCloud Sync is useful to you, you can support it on [GitHub Sponsors](https://github.com/sponsors/jgalvez21). ♥

## License

MIT. The package includes [rclone](https://rclone.org), also MIT. Not made by or connected with Apple; iCloud is a trademark of Apple Inc.
