#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Install the AIO v2 power menu into an existing Waybar desktop."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile


MODULE = "custom/aiov2-power"
CSS_START = "/* BEGIN AIO v2 power controls */"
CSS_END = "/* END AIO v2 power controls */"
CSS = f"""{CSS_START}
#custom-aiov2-power {{
  font-family: "DejaVu Sans", sans-serif;
  font-size: 16px;
  padding: 0 10px;
  margin: 6px 0;
  border-radius: 6px;
  background: transparent;
  color: #ededed;
}}
#custom-aiov2-power:hover {{ background: #262626; }}
#custom-aiov2-power.saving {{ color: #a6a6a6; }}
#custom-aiov2-power.error {{ color: #e2b455; }}
{CSS_END}"""


def clean_jsonc(source, remove_trailing_commas=True):
    """Mask comments/trailing commas without shifting JSON token offsets."""
    result = list(source)
    index = 0
    in_string = False
    while index < len(source):
        char = source[index]
        if in_string:
            if char == "\\":
                index += 2
                continue
            if char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif source.startswith("//", index):
            end = source.find("\n", index)
            end = len(source) if end < 0 else end
            result[index:end] = " " * (end - index)
            index = end
            continue
        elif source.startswith("/*", index):
            end = source.find("*/", index + 2)
            if end < 0:
                raise ValueError("Waybar config has an unterminated comment")
            end += 2
            result[index:end] = ["\n" if c == "\n" else " " for c in source[index:end]]
            index = end
            continue
        index += 1
    masked = "".join(result)
    if not remove_trailing_commas:
        return masked
    # At this point strings are still intact, so skip them when removing commas.
    in_string = False
    index = 0
    while index < len(masked):
        char = masked[index]
        if in_string:
            if char == "\\":
                index += 2
                continue
            if char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char == ",":
            following = index + 1
            while following < len(masked) and masked[following].isspace():
                following += 1
            if following < len(masked) and masked[following] in "]}":
                result[index] = " "
        index += 1
    return "".join(result)


def config_properties(source):
    cleaned = clean_jsonc(source)
    config = json.loads(cleaned)
    if not isinstance(config, dict):
        raise ValueError("Expected one Waybar configuration object")
    decoder = json.JSONDecoder()
    position = cleaned.index("{") + 1
    properties = {}
    while True:
        while cleaned[position].isspace() or cleaned[position] == ",":
            position += 1
        if cleaned[position] == "}":
            return config, properties, position
        key, end = decoder.raw_decode(cleaned, position)
        if key in properties:
            raise ValueError(f"Duplicate Waybar property: {key}")
        position = cleaned.index(":", end) + 1
        while cleaned[position].isspace():
            position += 1
        _, end = decoder.raw_decode(cleaned, position)
        properties[key] = (position, end)
        position = end


def set_property(source, key, value):
    _, properties, close = config_properties(source)
    rendered = json.dumps(value, ensure_ascii=False, indent=2).replace("\n", "\n  ")
    if key in properties:
        start, end = properties[key]
        return source[:start] + rendered + source[end:]
    insertion = f"\n  {json.dumps(key)}: {rendered}\n"
    if properties:
        last_end = max(end for _, end in properties.values())
        # A top-level trailing comma may already be present before comments.
        tail = clean_jsonc(source[last_end:close], remove_trailing_commas=False)
        if "," not in tail:
            source = source[:last_end] + "," + source[last_end:]
            close += 1
    return source[:close] + insertion + source[close:]


def update_config(source, launcher, opener=None):
    config, _, _ = config_properties(source)
    modules = config.get("modules-right")
    if not isinstance(modules, list) or not all(isinstance(item, str) for item in modules):
        raise ValueError("Waybar config must contain a modules-right array of names")
    modules = [item for item in modules if item != MODULE]
    index = next((modules.index(item) for item in
                  ("custom/evening-light", "battery", "clock") if item in modules), len(modules))
    modules.insert(index, MODULE)
    command = shlex.quote(str(launcher))
    menu_command = f"{shlex.quote(str(opener))} {command}" if opener else command
    source = set_property(source, "modules-right", modules)
    source = set_property(source, MODULE, {
        "exec": f"{command} --waybar",
        "return-type": "json",
        "interval": 15,
        "signal": 8,
        "format": "{}",
        "on-click": f"{menu_command} --menu",
        "exec-on-event": False,
        "tooltip": True,
    })
    config_properties(source)  # Validate the exact bytes that will be installed.
    return source


def update_css(source):
    if CSS_START not in source and CSS_END not in source:
        return source + ("\n" if source.endswith("\n") else "\n\n") + CSS + "\n"
    if source.count(CSS_START) != 1 or source.count(CSS_END) != 1:
        raise ValueError("Waybar style has incomplete or repeated AIO power markers")
    start, end = source.index(CSS_START), source.index(CSS_END)
    if end < start:
        raise ValueError("Waybar style has reversed AIO power markers")
    return source[:start] + CSS + source[end + len(CSS_END):]


def desktop_exec(path):
    """Desktop Exec quoting is not shell quoting; percent is a field marker."""
    escaped = str(path).replace("\\", "\\\\").replace('"', '\\"')
    escaped = escaped.replace("`", "\\`").replace("$", "\\$").replace("%", "%%")
    return f'"{escaped}" --menu'


def build_plan(home, source_root):
    """Read and validate everything before creating files or directories."""
    home = Path(home).resolve()
    source_root = Path(source_root).resolve()
    destination = home / ".local/share/aiov2-power"
    launcher = home / ".local/bin/aiov2-power"
    opener = home / ".local/bin/uconsole-open"
    if not opener.is_file() or not os.access(opener, os.X_OK):
        opener = None
    config = home / ".config/waybar/config.jsonc"
    style = home / ".config/waybar/style.css"
    plan = {}
    for source, target in (
        ("tools/aiov2_power.py", "aiov2_power.py"),
        ("hog/__init__.py", "hog/__init__.py"),
        ("hog/aio_power.py", "hog/aio_power.py"),
    ):
        content = (source_root / source).read_bytes()
        compile(content, source, "exec")
        plan[destination / target] = (content, 0o644)
    launch_text = "#!/bin/sh\nexec /usr/bin/python3 " + shlex.quote(str(destination / "aiov2_power.py")) + ' "$@"\n'
    plan[launcher] = (launch_text.encode(), 0o755)
    plan[config] = (update_config(config.read_text(), launcher, opener).encode(), config.stat().st_mode & 0o777)
    plan[style] = (update_css(style.read_text()).encode(), style.stat().st_mode & 0o777)
    desktop = "\n".join((
        "[Desktop Entry]", "Type=Application", "Name=AIO v2 Power",
        "Comment=Manage AIO v2 modules and energy saving", "Icon=preferences-system-power",
        "Exec=" + desktop_exec(launcher), "Terminal=false", "Categories=Settings;HardwareSettings;", "",
    ))
    plan[home / ".local/share/applications/aiov2-power.desktop"] = (desktop.encode(), 0o644)
    return plan


def atomic_write(path, content, mode):
    # Dotfile managers link Waybar's config into a repository. Write through
    # the link so the managed copy changes and the link survives; replacing
    # the link with a plain file silently detached it from its repository.
    target = path.resolve() if path.is_symlink() else path
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".aiov2-", dir=target.parent)
    try:
        with os.fdopen(descriptor, "wb") as output:
            output.write(content)
            os.fchmod(output.fileno(), mode)
        os.replace(temporary, target)
    finally:
        Path(temporary).unlink(missing_ok=True)


def install(home, source_root, reload=True):
    home = Path(home).resolve()
    plan = build_plan(home, source_root)
    changes = {path: value for path, value in plan.items()
               if not path.is_file() or path.read_bytes() != value[0]
               or path.stat().st_mode & 0o777 != value[1]}
    backup = None
    if changes:
        backup_root = home / ".local/state/aiov2-power/backups"
        backup_root.mkdir(parents=True, exist_ok=True)
        prefix = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-")
        backup = Path(tempfile.mkdtemp(prefix=prefix, dir=backup_root))
        existed = set()
        for path in changes:
            if path.exists():
                saved = backup / path.relative_to(home)
                saved.parent.mkdir(parents=True, exist_ok=True)
                # Save what a link points at: that content is what the write
                # replaces, and a relative link copied into the backup tree
                # would dangle there.
                shutil.copy2(path, saved)
                existed.add(path)
        replaced = []
        try:
            for path, (content, mode) in changes.items():
                atomic_write(path, content, mode)
                replaced.append(path)
        except OSError:
            for path in reversed(replaced):
                if path in existed:
                    saved = backup / path.relative_to(home)
                    atomic_write(path, saved.read_bytes(), saved.stat().st_mode & 0o777)
                else:
                    (path.resolve() if path.is_symlink() else path).unlink(missing_ok=True)
            raise
    if reload:
        subprocess.run(["systemctl", "--user", "reload", "waybar.service"], check=True, timeout=15)
    return backup


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path, default=Path.home(), help="Target home directory")
    parser.add_argument("--no-reload", action="store_true", help="Install without reloading Waybar")
    args = parser.parse_args(argv)
    backup = None
    try:
        if not Path("/usr/local/bin/aiov2_ctl").is_file() or not shutil.which("pinctrl"):
            raise ValueError("Install aiov2_ctl and pinctrl before adding the power controls")
        subprocess.run(["/usr/bin/python3", "-c", "import gi; gi.require_version('Gtk', '3.0')"],
                       check=True, timeout=10, capture_output=True)
        backup = install(args.home, Path(__file__).resolve().parents[1], reload=False)
        if not args.no_reload:
            subprocess.run(["systemctl", "--user", "reload", "waybar.service"], check=True, timeout=15)
    except (OSError, ValueError, SyntaxError, subprocess.SubprocessError) as error:
        failed_reload = (isinstance(error, subprocess.CalledProcessError)
                         and list(error.cmd)[:3] == ["systemctl", "--user", "reload"])
        if failed_reload:
            print("Installed AIO v2 power controls.")
            if backup:
                print(f"Previous files: {backup}")
            parser.exit(1, f"Waybar did not reload: {error}\n")
        parser.exit(1, f"AIO taskbar installation: {error}\n")
    print("Installed AIO v2 power controls.")
    if backup:
        print(f"Previous files: {backup}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
