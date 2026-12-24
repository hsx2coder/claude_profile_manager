"""Kiểm thử backend (không cần GTK). Chạy: python3 -m unittest discover -s tests -v"""
from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PIL import Image, ImageDraw  # noqa: E402

from src import archive, browsers, cli_auth, icons, integration, mimeapps, processes  # noqa: E402
from src.config import MetaStore, Settings  # noqa: E402
from src.profiles import ProfileError, ProfileManager, validate_name  # noqa: E402
from src.util import clean_env, desktop_exec_quote  # noqa: E402


class Env(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        r = Path(self.tmp.name)
        self.root = r
        base_icon = r / "base.png"
        Image.new("RGBA", (256, 256), (200, 120, 80, 255)).save(base_icon)
        (r / "home/.claude").mkdir(parents=True)
        self.s = Settings(
            dummy_root=str(r / "dummy"), app_dir=str(r / "apps"), desktop_dir=str(r / "Desktop"),
            icon_dir=str(r / "icons/hicolor/256x256/apps"), mimeapps=str(r / "mimeapps.list"),
            default_data_dir=str(r / "config-Claude"), launcher=str(r / "bin/claude-profile-launch"),
            appid_so=str(r / "lib/none.so"), base_icon=str(base_icon), cli_root=str(r / "cli"),
            wrapper_dir=str(r / "bin"), claude_desktop_bin="/bin/true", route_guard_seconds=0,
            desktop_claude_dir=str(r / "home/.claude"),
        )
        self.store = MetaStore(r / "profiles.json")
        self.pm = ProfileManager(self.s, self.store)

    def tearDown(self) -> None:
        self.tmp.cleanup()


class NameTests(unittest.TestCase):
    def test_validate(self):
        self.assertIsNone(validate_name("tudv"))
        self.assertIsNone(validate_name("a_b-1"))
        for bad in ("", "Tu", "-x", "default", "popup", "a" * 33, "a b", "desktop-update"):
            self.assertIsNotNone(validate_name(bad), bad)

    def test_exec_quote(self):
        self.assertEqual(desktop_exec_quote("/usr/bin/x"), "/usr/bin/x")
        self.assertEqual(desktop_exec_quote("/a b/c"), '"/a b/c"')
        self.assertEqual(desktop_exec_quote("50%"), "50%%")
        self.assertEqual(desktop_exec_quote('a"$b'), '"a\\"\\$b"')


class SettingsTests(unittest.TestCase):
    def test_desktop_binary_falls_back_to_user_install(self):
        system_bin = "/usr/bin/claude-desktop"
        home = Path("/test/home")
        user_bin = str(home / ".local/bin/claude-desktop")
        with tempfile.TemporaryDirectory() as dirname:
            path = Path(dirname) / "settings.json"
            path.write_text(json.dumps({"claude_desktop_bin": system_bin}), encoding="utf-8")
            with patch("src.config._home", return_value=home), patch(
                "src.config.shutil.which", side_effect=lambda command: user_bin if command == user_bin else None
            ):
                self.assertEqual(Settings().claude_desktop_bin, user_bin)
                self.assertEqual(Settings.load(path).claude_desktop_bin, user_bin)
                self.assertEqual(Settings(claude_desktop_bin="/custom/claude").claude_desktop_bin, "/custom/claude")

    def test_resolves_bundled_icon_through_launcher_symlink(self):
        with tempfile.TemporaryDirectory() as dirname:
            root = Path(dirname)
            bundle = root / "Claude Desktop"
            resources = bundle / "resources"
            resources.mkdir(parents=True)
            binary = bundle / "claude-desktop"
            binary.touch()
            link = root / "claude-desktop"
            link.symlink_to(binary)
            bundled_icon = resources / "icon.png"
            bundled_icon.touch()
            s = Settings(claude_desktop_bin=str(link))
            with patch.dict(os.environ, {"XDG_DATA_HOME": dirname, "XDG_DATA_DIRS": dirname}):
                self.assertEqual(s.resolved_base_icon, str(bundled_icon))
            self.assertEqual(s.base_icon, "")

    def test_resolves_user_theme_icon_and_keeps_explicit_override(self):
        with tempfile.TemporaryDirectory() as dirname:
            root = Path(dirname)
            icon = root / "icons/hicolor/256x256/apps/claude-desktop.png"
            icon.parent.mkdir(parents=True)
            icon.touch()
            bundle_icon = root / "resources/icon.png"
            bundle_icon.parent.mkdir()
            bundle_icon.touch()
            s = Settings(claude_desktop_bin=str(root / "claude-desktop"))
            with patch.dict(os.environ, {"XDG_DATA_HOME": dirname}):
                self.assertEqual(s.resolved_base_icon, str(icon))
                s.base_icon = str(root / "custom.png")
                self.assertEqual(s.resolved_base_icon, s.base_icon)


class CreateTests(Env):
    def test_create_writes_everything(self):
        p = self.pm.create("alice", display_name="Alice", desktop_shortcut=True)
        self.assertTrue(p.has_data and p.has_app_desktop and p.has_user_desktop and p.has_icon)
        entry = Path(p.app_desktop).read_text()
        self.assertIn(f"Exec={self.s.launcher} alice %U", entry)
        self.assertIn("Name=Claude (Alice)", entry)
        self.assertIn("StartupWMClass=claude-alice", entry)
        self.assertTrue(os.access(self.s.launcher, os.X_OK))
        self.assertIn("--user-data-dir=", Path(self.s.launcher).read_text())
        with Image.open(p.icon_path) as im:
            self.assertEqual(im.size, (256, 256))
        self.assertRegex(self.store.get("alice")["color"], r"^#[0-9a-f]{6}$")
        self.assertIn("alice", self.pm.discover())

    def test_colors_distinct(self):
        self.pm.create("alice")
        self.pm.create("bob")
        self.assertNotEqual(self.store.get("alice")["color"], self.store.get("bob")["color"])

    def test_launcher_refreshes_managed_file_and_preserves_custom_script(self):
        self.assertTrue(self.pm.ensure_launcher())
        launcher = Path(self.s.launcher)
        self.s.claude_desktop_bin = str(self.root / "Claude Desktop" / "claude-desktop")
        self.assertTrue(self.pm.ensure_launcher())
        self.assertEqual(launcher.read_text(), self.pm.launcher_script())
        self.assertFalse(self.pm.ensure_launcher())
        custom_script = "#!/usr/bin/env bash\nexec /my/claude \"$@\"\n"
        launcher.write_text(custom_script)
        self.assertFalse(self.pm.ensure_launcher())
        self.assertEqual(launcher.read_text(), custom_script)

    def test_explicit_color_and_letter(self):
        p = self.pm.create("carol", color="#112233", letter="Z")
        self.assertEqual(icons.read_badge_color(p.icon_path), "#112233")

    def test_generated_icon_fits_desktop_icon_margins(self):
        p = self.pm.create("carol", color="#112233", letter="W")
        with Image.open(p.icon_path) as im:
            self.assertEqual(im.size, (256, 256))
            visible = im.getchannel("A").point(lambda value: 255 if value >= 128 else 0)
            self.assertEqual(visible.getbbox(), (16, 16, 240, 240))
            badge = Image.new("1", im.size)
            badge.putdata([pixel == (17, 34, 51, 255) for pixel in im.getdata()])
            left, top, right, bottom = badge.getbbox()
            self.assertLessEqual(max(right - left, bottom - top), 72)

    def test_desktop_icon_normalizes_visible_artwork_inside_transparent_padding(self):
        image = Image.new("RGBA", (256, 256))
        image.paste((200, 120, 80, 255), (32, 32, 224, 224))
        image.paste((200, 120, 80, 10), (0, 0, 10, 10))
        path = self.root / "padded.png"
        image.save(path)
        alpha = icons.load_desktop_icon(str(path)).getchannel("A")
        self.assertEqual(alpha.point(lambda value: 255 if value >= 128 else 0).getbbox(), (16, 16, 240, 240))

    def test_reads_legacy_badge_color_without_metadata(self):
        image = Image.new("RGBA", (256, 256), (200, 120, 80, 255))
        ImageDraw.Draw(image).ellipse((152, 152, 248, 248), fill=(17, 34, 51, 255))
        path = self.root / "legacy.png"
        image.save(path)
        self.assertEqual(icons.read_badge_color(str(path)), "#112233")

    def test_badge_color_with_wide_letters(self):
        for i, letter in enumerate(("W", "MW", "WW", "AB", "@")):
            p = self.pm.create(f"wide{i}", color="#112233", letter=letter)
            self.assertEqual(icons.read_badge_color(p.icon_path), "#112233", letter)

    def test_no_desktop_shortcut_then_toggle(self):
        p = self.pm.create("dave", desktop_shortcut=False)
        self.assertFalse(p.has_user_desktop)
        p = self.pm.update_meta("dave", desktop_shortcut=True, note="ghi chú")
        self.assertTrue(p.has_user_desktop)
        self.assertIn("Comment=ghi chú", Path(p.user_desktop).read_text())

    def test_invalid_name(self):
        with self.assertRaises(ProfileError):
            self.pm.create("Bad Name")

    def test_extra_args(self):
        self.pm.create("eve", extra_args="--ozone-platform=wayland --flag='a b'")
        txt = Path(self.pm.app_desktop("eve")).read_text()
        self.assertIn('eve --ozone-platform=wayland "--flag=a b" %U', txt)
        argv, _ = self.pm.launch_argv("eve", "claude://x")
        self.assertEqual(argv[-3:], ["--ozone-platform=wayland", "--flag=a b", "claude://x"])


class CloneTests(Env):
    def _make_source(self) -> Path:
        src = Path(self.s.default_data_dir)
        (src / "Cache").mkdir(parents=True)
        (src / "Cache/big").write_text("x")
        (src / "Local Storage").mkdir()
        (src / "Local Storage/db").write_text("ls")
        (src / "claude_desktop_config.json").write_text('{"mcpServers":{}}')
        (src / "config.json").write_text('{"oauth:tokenCache":"secret"}')
        os.symlink("/nonexistent", src / "SingletonLock")
        return src

    def test_full_clone_excludes_caches(self):
        self._make_source()
        p = self.pm.create("full", clone_from="default", clone_mode="full")
        d = Path(p.data_dir)
        self.assertTrue((d / "Local Storage/db").exists())
        self.assertTrue((d / "config.json").exists())
        self.assertFalse((d / "Cache").exists())
        self.assertFalse(os.path.lexists(d / "SingletonLock"))

    def test_config_clone_has_no_tokens(self):
        self._make_source()
        p = self.pm.create("cfg", clone_from="default", clone_mode="config")
        d = Path(p.data_dir)
        self.assertTrue((d / "claude_desktop_config.json").exists())
        self.assertFalse((d / "config.json").exists())
        self.assertFalse((d / "Local Storage").exists())

    def test_duplicate_copies_meta_and_cli(self):
        self.pm.create("src", note="n1", extra_args="--x")
        self.store.update("src", cli={"env": {"FOO": "1"}})
        cdir = Path(self.s.cli_root) / "src"
        cdir.mkdir(parents=True)
        (cdir / "settings.json").write_text("{}")
        self.pm.duplicate("src", "dst", clone_mode="config", copy_cli=True)
        m = self.store.get("dst")
        self.assertEqual(m["note"], "n1")
        self.assertEqual(m["cli"]["env"], {"FOO": "1"})
        self.assertTrue((Path(self.s.cli_root) / "dst/settings.json").exists())


class RouteTests(Env):
    def test_route_roundtrip_and_preserve(self):
        Path(self.s.mimeapps).write_text("[Default Applications]\ntext/html=firefox.desktop\n")
        self.pm.create("alice")
        self.pm.set_route("alice")
        self.assertEqual(self.pm.route_target(), "alice")
        txt = Path(self.s.mimeapps).read_text()
        self.assertIn("text/html=firefox.desktop", txt)
        self.assertIn("x-scheme-handler/claude=claude-alice.desktop", txt)
        self.pm.set_route("popup")
        self.assertEqual(self.pm.route_target(), "popup")
        self.pm.set_route("default")
        self.assertEqual(self.pm.route_target(), "default")
        added = mimeapps.get_added(self.s.mimeapps)
        self.assertEqual(added[0], "com.anthropic.Claude.desktop")
        self.assertIn("claude-alice.desktop", added)
        with self.assertRaises(ProfileError):
            self.pm.set_route("ghost")


class RemoveRenameTests(Env):
    def test_remove_resets_route(self):
        Path(self.s.app_dir).mkdir(parents=True)
        Path(self.s.app_dir, self.s.dispatcher_desktop).write_text("[Desktop Entry]\n")
        self.pm.create("alice")
        self.pm.set_route("alice")
        plan = self.pm.removal_plan("alice", keep_data=False, remove_cli=False)
        self.assertTrue(any("Xóa user data" in x for x in plan))
        self.pm.remove("alice")
        self.assertFalse(os.path.exists(self.pm.data_dir("alice")))
        self.assertFalse(os.path.exists(self.pm.icon_path("alice")))
        self.assertEqual(self.pm.route_target(), "popup")
        self.assertNotIn("claude-alice.desktop", mimeapps.get_added(self.s.mimeapps))
        self.assertNotIn("alice", self.pm.discover())

    def test_remove_keep_data_and_cli(self):
        self.pm.create("bob")
        cdir = Path(self.s.cli_root) / "bob"
        cdir.mkdir(parents=True)
        cli_auth.write_wrapper(self.s, "bob", self.store.get("bob"))
        Path(self.pm.data_dir("bob"), "keep.txt").write_text("giữ")
        self.pm.remove("bob", keep_data=True, remove_cli=True)
        # dữ liệu được chuyển vào .removed/, profile không còn xuất hiện lại
        self.assertFalse(os.path.exists(self.pm.data_dir("bob")))
        kept = list(Path(self.pm.removed_root()).glob("bob-*"))
        self.assertEqual(len(kept), 1)
        self.assertEqual((kept[0] / "keep.txt").read_text(), "giữ")
        self.assertNotIn("bob", self.pm.discover())
        self.assertEqual(self.store.names(), [])
        self.assertFalse(cdir.exists())
        self.assertFalse(os.path.exists(cli_auth.wrapper_path(self.s, "bob")))
        # xóa lần nữa với cùng tên không đè lên bản đã giữ
        self.pm.create("bob")
        self.pm.remove("bob", keep_data=True)
        self.assertEqual(len(list(Path(self.pm.removed_root()).glob("bob-*"))), 2)

    def test_remove_keeps_foreign_wrapper(self):
        self.pm.create("carl")
        w = Path(cli_auth.wrapper_path(self.s, "carl"))
        w.parent.mkdir(parents=True, exist_ok=True)
        w.write_text("#!/bin/sh\necho mine\n")
        self.assertFalse(any("Xóa lệnh CLI" in x for x in self.pm.removal_plan("carl", keep_data=False,
                                                                                remove_cli=False)))
        self.pm.remove("carl")
        self.assertTrue(w.exists())

    def test_rename_refuses_existing_cli_dir(self):
        self.pm.create("old")
        (Path(self.s.cli_root) / "old").mkdir(parents=True)
        (Path(self.s.cli_root) / "new").mkdir(parents=True)
        with self.assertRaises(ProfileError):
            self.pm.rename("old", "new")
        # không thay đổi gì
        self.assertTrue(os.path.isdir(self.pm.data_dir("old")))
        self.assertTrue(os.path.exists(self.pm.app_desktop("old")))
        self.assertTrue((Path(self.s.cli_root) / "old").is_dir())

    def test_rename_refuses_foreign_wrapper(self):
        self.pm.create("old")
        cli_auth.write_wrapper(self.s, "old", self.store.get("old"))
        Path(cli_auth.wrapper_path(self.s, "new")).write_text("#!/bin/sh\necho mine\n")
        with self.assertRaises(ProfileError):
            self.pm.rename("old", "new")
        self.assertTrue(os.path.isdir(self.pm.data_dir("old")))

    def test_discover_ignores_foreign_files(self):
        Path(self.s.app_dir).mkdir(parents=True)
        Path(self.s.app_dir, "claude-desktop-beta.desktop").write_text("[Desktop Entry]\nExec=/opt/x %U\n")
        Path(self.s.app_dir, "claude-legacy.desktop").write_text(
            "[Desktop Entry]\nExec=/home/u/.local/bin/claude-profile-launch legacy %U\n")
        Path(self.s.icon_dir).mkdir(parents=True)
        Path(self.s.icon_dir, "claude-orphan.png").write_bytes(b"")
        Path(self.s.dummy_root, ".removed").mkdir(parents=True)
        self.assertEqual(self.pm.discover(), ["legacy"])

    def test_rename(self):
        self.pm.create("old", desktop_shortcut=True)
        color = self.store.get("old")["color"]
        (Path(self.s.cli_root) / "old").mkdir(parents=True)
        self.pm.set_route("old")
        p = self.pm.rename("old", "new")
        self.assertTrue(p.has_data and p.has_icon and p.has_app_desktop and p.has_user_desktop)
        self.assertFalse(os.path.exists(self.pm.data_dir("old")))
        self.assertFalse(os.path.exists(self.pm.app_desktop("old")))
        self.assertTrue((Path(self.s.cli_root) / "new").is_dir())
        self.assertEqual(self.pm.route_target(), "new")
        self.assertEqual(self.store.get("new")["color"], color)
        self.assertEqual(icons.read_badge_color(p.icon_path), color)
        with self.assertRaises(ProfileError):
            self.pm.rename("new", "default")


class CliTests(Env):
    def test_config_dir_modes(self):
        meta = self.store.get("x")
        self.assertEqual(cli_auth.config_dir(self.s, "x", meta), os.path.join(self.s.cli_root, "x"))
        meta["cli"]["mode"] = "shared"
        self.assertIsNone(cli_auth.config_dir(self.s, "x", meta))
        meta["cli"].update(mode="custom", custom_dir="~/foo")
        self.assertEqual(cli_auth.config_dir(self.s, "x", meta), os.path.expanduser("~/foo"))

    def test_build_env(self):
        base = {"PATH": "/usr/bin", "CLAUDE_CODE_SESSION_ID": "s", "CLAUDECODE": "1",
                "ANTHROPIC_API_KEY": "k", "CLAUDE_CONFIG_DIR": "/elsewhere"}
        meta = self.store.get("x")
        meta["cli"]["env"] = {"ANTHROPIC_MODEL": "m"}
        env = cli_auth.build_env(self.s, "x", meta, base)
        self.assertEqual(env["CLAUDE_CONFIG_DIR"], os.path.join(self.s.cli_root, "x"))
        self.assertNotIn("CLAUDE_CODE_SESSION_ID", env)
        self.assertNotIn("CLAUDECODE", env)
        self.assertNotIn("ANTHROPIC_API_KEY", env)
        self.assertEqual(env["ANTHROPIC_MODEL"], "m")
        meta["cli"]["mode"] = "shared"
        env = cli_auth.build_env(self.s, "x", meta, base)
        self.assertNotIn("CLAUDE_CONFIG_DIR", env)
        self.assertEqual(env["ANTHROPIC_API_KEY"], "k")
        self.assertNotIn("CLAUDECODE", clean_env(base))

    def test_wrapper(self):
        meta = self.store.get("w")
        meta["cli"]["env"] = {"FOO": "a b"}
        path = cli_auth.write_wrapper(self.s, "w", meta)
        txt = Path(path).read_text()
        self.assertIn(f"export CLAUDE_CONFIG_DIR={os.path.join(self.s.cli_root, 'w')}", txt)
        self.assertIn("export FOO='a b'", txt)
        self.assertTrue(os.stat(path).st_mode & stat.S_IXUSR)
        foreign = Path(cli_auth.wrapper_path(self.s, "f"))
        foreign.write_text("#!/bin/sh\necho mine\n")
        with self.assertRaises(FileExistsError):
            cli_auth.write_wrapper(self.s, "f", self.store.get("f"))
        with self.assertRaises(PermissionError):
            cli_auth.remove_wrapper(self.s, "f")

    def test_wrapper_runs_fake_binary(self):
        fake = self.root / "fakeclaude"
        fake.write_text('#!/bin/sh\necho "DIR=$CLAUDE_CONFIG_DIR ARGS=$*"\n')
        fake.chmod(0o755)
        self.s.cli_binary = str(fake)
        path = cli_auth.write_wrapper(self.s, "w", self.store.get("w"))
        import subprocess
        out = subprocess.run([path, "hello"], capture_output=True, text=True, env={"PATH": "/usr/bin:/bin",
                             "HOME": str(self.root / "home")}).stdout
        self.assertIn(f"DIR={os.path.join(self.s.cli_root, 'w')} ARGS=hello", out)

    def test_status_with_fake_binary(self):
        fake = self.root / "fakeclaude"
        fake.write_text('#!/bin/sh\necho "{\\"loggedIn\\": true, \\"authMethod\\": \\"claude.ai\\", '
                        '\\"email\\": \\"$CLAUDE_CONFIG_DIR\\"}"\n')
        fake.chmod(0o755)
        st = cli_auth.status(self.s, "z", self.store.get("z"), binary=str(fake))
        self.assertTrue(st["loggedIn"])
        ok, text = cli_auth.summarize_status(st)
        self.assertTrue(ok)
        self.assertIn(os.path.join(self.s.cli_root, "z"), text)
        self.assertTrue(os.path.isdir(os.path.join(self.s.cli_root, "z")))

    def test_login_argv(self):
        meta = self.store.get("x")
        self.assertEqual(cli_auth.login_argv("c", meta), ["c", "auth", "login", "--claudeai"])
        meta["cli"].update(login_method="console", email="a@b.c")
        self.assertEqual(cli_auth.login_argv("c", meta), ["c", "auth", "login", "--console", "--email", "a@b.c"])

    def test_seed(self):
        src = self.root / "home/.claude"
        (src / "settings.json").write_text('{"a":1}')
        (src / "agents").mkdir()
        (src / "agents/x.md").write_text("x")
        (src / ".credentials.json").write_text("SECRET")
        (src / ".claude.json").write_text(json.dumps({"mcpServers": {"m1": {"command": "x"}}}))
        out = cli_auth.seed_config(self.s, "s", self.store.get("s"), ["settings.json", "agents", "mcp"],
                                   source_dir=str(src))
        dest = Path(self.s.cli_root) / "s"
        self.assertTrue((dest / "settings.json").exists())
        self.assertTrue((dest / "agents/x.md").exists())
        self.assertFalse((dest / ".credentials.json").exists())
        self.assertEqual(json.loads((dest / ".claude.json").read_text())["mcpServers"], {"m1": {"command": "x"}})
        self.assertTrue(any("MCP" in x for x in out))

    def test_bundled_prefers_default_on_same_version(self):
        for root in (os.path.join(self.s.dummy_root, "hungvt"), self.s.default_data_dir):
            b = Path(root, "claude-code", "2.1.317", "abc", "claude")
            b.parent.mkdir(parents=True)
            b.write_text("#!/bin/sh\n")
            b.chmod(0o755)
        newer = Path(self.s.dummy_root, "tudv", "claude-code", "2.1.400", "abc", "claude")
        newer.parent.mkdir(parents=True)
        newer.write_text("#!/bin/sh\n")
        newer.chmod(0o755)
        found = cli_auth.bundled_binaries(self.s)
        self.assertEqual(found[0], str(newer))
        self.assertTrue(found[1].startswith(self.s.default_data_dir))

    def test_marker_env(self):
        env = cli_auth.build_env(self.s, "x", self.store.get("x"), {"PATH": "/bin"})
        self.assertEqual(env[cli_auth.PROFILE_ENV], "x")
        self.assertNotIn(cli_auth.PROFILE_ENV, clean_env({cli_auth.PROFILE_ENV: "y"}))
        self.assertIn(f"{cli_auth.PROFILE_ENV}=x", cli_auth.command_with_env(self.s, "x", self.store.get("x"), ["c"]))

    def test_command_with_env(self):
        cmd = cli_auth.command_with_env(self.s, "x", self.store.get("x"), ["claude"])
        self.assertEqual(cmd[0], "env")
        self.assertIn(f"CLAUDE_CONFIG_DIR={os.path.join(self.s.cli_root, 'x')}", cmd)
        self.assertEqual(cmd[-1], "claude")


class BrowserTests(unittest.TestCase):
    FOUND = [browsers.Browser("firefox", "Firefox", "--private-window", False),
             browsers.Browser("com.google.Chrome", "Google Chrome (Flatpak)", "--incognito", True)]

    def test_open_argv(self):
        url = "https://claude.com/cai/oauth/authorize?x=1&y=2"
        self.assertIsNone(browsers.open_argv(url, "manual", found=self.FOUND))
        self.assertEqual(browsers.open_argv(url, "private", "com.google.Chrome", found=self.FOUND),
                         ["flatpak", "run", "com.google.Chrome", "--incognito", url])
        argv = browsers.open_argv(url, "private", "firefox", found=self.FOUND)
        self.assertEqual(argv[1:], ["--private-window", url])
        self.assertEqual(browsers.open_argv(url, "default", found=self.FOUND), ["xdg-open", url])
        self.assertEqual(browsers.open_argv(url, "private", found=[]), ["xdg-open", url])

    def test_record_helper_captures_url(self):
        import subprocess
        with tempfile.TemporaryDirectory() as t:
            helper = browsers.write_record_helper(os.path.join(t, "b.sh"), os.path.join(t, "url"))
            url = "https://claude.com/cai/oauth/authorize?a=1&b='q' $(x)"
            self.assertEqual(subprocess.run([helper, url]).returncode, 0)
            self.assertEqual(Path(t, "url").read_text().strip(), url)

    def test_open_helper(self):
        with tempfile.TemporaryDirectory() as t:
            self.assertIsNone(browsers.write_open_helper(os.path.join(t, "a.sh"), "default"))
            p = browsers.write_open_helper(os.path.join(t, "m.sh"), "manual")
            self.assertIn('$1', Path(p).read_text())
            self.assertTrue(os.access(p, os.X_OK))


class ArchiveTests(Env):
    def test_roundtrip(self):
        self.pm.create("orig", note="hello")
        d = Path(self.pm.data_dir("orig"))
        (d / "Local Storage").mkdir()
        (d / "Local Storage/db").write_text("data")
        (d / "Cache").mkdir()
        (d / "Cache/c").write_text("cache")
        cdir = Path(self.s.cli_root) / "orig"
        cdir.mkdir(parents=True)
        (cdir / "settings.json").write_text("{}")
        (cdir / ".credentials.json").write_text("SECRET")
        out = str(self.root / "orig.tar.gz")
        archive.export_profile(self.pm, "orig", out)
        self.assertEqual(archive.read_manifest(out)["name"], "orig")
        name = archive.import_profile(self.pm, out, "copy", desktop_shortcut=False)
        self.assertEqual(name, "copy")
        nd = Path(self.pm.data_dir("copy"))
        self.assertEqual((nd / "Local Storage/db").read_text(), "data")
        self.assertFalse((nd / "Cache").exists())
        ncli = Path(self.s.cli_root) / "copy"
        self.assertTrue((ncli / "settings.json").exists())
        self.assertFalse((ncli / ".credentials.json").exists())
        self.assertEqual(self.store.get("copy")["note"], "hello")
        with self.assertRaises(ProfileError):
            archive.import_profile(self.pm, out, "copy")


class IntegrationTests(Env):
    def test_repair_default_creates_launcher_and_icon_without_touching_data(self):
        data_dir = Path(self.s.default_data_dir)
        data_dir.mkdir()
        data = data_dir / "config.json"
        data.write_text('{"example": true}', encoding="utf-8")
        mime = Path(self.s.mimeapps)
        mime.write_text("[Default Applications]\nx-scheme-handler/claude=other.desktop\n", encoding="utf-8")
        route = mime.read_bytes()

        with patch.dict(os.environ, {
            "XDG_DATA_HOME": str(self.root / "empty-xdg"), "XDG_DATA_DIRS": str(self.root / "empty-xdg"),
        }):
            repaired = integration.repair_default_desktop(self.s)

        entry = Path(self.s.app_dir) / self.s.default_desktop_file
        icon = Path(self.s.icon_dir) / "com.anthropic.Claude-cpm.png"
        self.assertEqual(repaired, entry)
        content = entry.read_text(encoding="utf-8")
        self.assertTrue(content.startswith("[Desktop Entry]\n"))
        exec_line = next(line for line in content.splitlines() if line.startswith("Exec="))
        self.assertEqual(Path(exec_line.removeprefix("Exec=").split()[0]).resolve(),
                         Path(self.s.claude_desktop_bin).resolve())
        self.assertIn(f"Icon={icon}\n", content)
        self.assertIn("MimeType=x-scheme-handler/claude;\n", content)
        self.assertIn("[Desktop Action ", content)
        self.assertNotIn("X-Claude-Generated", content)
        with Image.open(icon) as image:
            self.assertEqual(image.size, (256, 256))
            alpha = image.getchannel("A").point(lambda value: 255 if value >= 128 else 0)
            self.assertEqual(alpha.getbbox(), (16, 16, 240, 240))
        self.assertEqual(mime.read_bytes(), route)
        self.assertEqual(data.read_text(encoding="utf-8"), '{"example": true}')
        self.assertFalse(Path(self.s.dummy_root).exists())

    def test_repair_default_preserves_custom_launcher_and_actions(self):
        entry = Path(self.s.app_dir) / self.s.default_desktop_file
        entry.parent.mkdir()
        main = (
            "[Desktop Entry]\n"
            "Name=Claude Custom\n"
            "Exec=custom-launcher %U\n"
            "Icon=old-icon\n"
            "X-Claude-Generated=true\n"
            "Actions=Existing;\n\n"
        )
        action = "[Desktop Action Existing]\nName=Existing\nExec=custom-action\nIcon=action-icon\n"
        entry.write_text(main + action, encoding="utf-8")

        self.assertEqual(integration.repair_default_desktop(self.s), entry)
        repaired = entry.read_text(encoding="utf-8")
        self.assertIn("Name=Claude Custom\n", repaired)
        self.assertIn("Exec=custom-launcher %U\n", repaired)
        self.assertIn("Actions=Existing;\n", repaired)
        self.assertIn(f"Icon={self.s.icon_dir}/com.anthropic.Claude-cpm.png\n", repaired)
        self.assertTrue(repaired.endswith(action))
        self.assertNotIn("X-Claude-Generated", repaired)
        self.assertNotIn("Icon=old-icon", repaired)
        self.assertEqual(integration.repair_default_desktop(self.s), entry)
        self.assertEqual(entry.read_text(encoding="utf-8"), repaired)

    def test_repair_default_copies_system_launcher_into_user_directory(self):
        data_dir = self.root / "system-xdg"
        template = data_dir / "applications" / self.s.default_desktop_file
        template.parent.mkdir(parents=True)
        vendor = "[Desktop Entry]\nName=Claude Vendor\nExec=vendor-launcher %U\nIcon=vendor-icon\n"
        template.write_text(vendor, encoding="utf-8")

        with patch.dict(os.environ, {"XDG_DATA_HOME": str(self.root / "empty-xdg"), "XDG_DATA_DIRS": str(data_dir)}):
            entry = integration.repair_default_desktop(self.s)

        self.assertEqual(entry, Path(self.s.app_dir) / self.s.default_desktop_file)
        self.assertIn("Exec=vendor-launcher %U\n", entry.read_text(encoding="utf-8"))
        self.assertEqual(template.read_text(encoding="utf-8"), vendor)

    def test_install_backs_up_legacy_dispatcher(self):
        Path(self.s.app_dir).mkdir(parents=True)
        legacy = Path(self.s.app_dir, self.s.dispatcher_desktop)
        legacy.write_text("[Desktop Entry]\nExec=zenity-thing %U\n")
        integration.install(self.s)
        self.assertTrue(integration.dispatcher_is_ours(self.s))
        self.assertIn("zenity-thing", Path(str(legacy) + ".bak").read_text())
        self.assertIn("--dispatch %u", legacy.read_text())
        integration.uninstall(self.s)
        self.assertIn("zenity-thing", legacy.read_text())

    def test_install_source_mode_writes_command_icon_menu(self):
        done = integration.install(self.s, dispatcher=False)
        cmd = Path(integration.user_command_path(self.s))
        self.assertIn(integration.COMMAND_MARKER, cmd.read_text())
        self.assertIn("-m src", cmd.read_text())
        self.assertTrue(Path(integration.user_icon_path(self.s)).read_bytes().lstrip().startswith(b"<"))
        menu = Path(integration.user_menu_path(self.s)).read_text()
        self.assertIn(f"Icon={integration.APP_ID}", menu)
        self.assertIn(integration.APP_MARKER, menu)
        self.assertTrue(any("Icon:" in d for d in done))
        integration.uninstall(self.s)
        self.assertFalse(cmd.exists())
        self.assertFalse(Path(integration.user_icon_path(self.s)).exists())
        self.assertFalse(Path(integration.user_menu_path(self.s)).exists())

    def test_install_refuses_foreign_command(self):
        cmd = Path(integration.user_command_path(self.s))
        cmd.parent.mkdir(parents=True, exist_ok=True)
        cmd.write_text("#!/bin/sh\necho mine\n")
        with self.assertRaises(OSError):
            integration.install(self.s, dispatcher=False)
        integration.uninstall(self.s)
        self.assertIn("echo mine", cmd.read_text())

    def test_system_mode_cleans_user_copies(self):
        integration.install(self.s, dispatcher=False)  # bản cài kiểu mã nguồn cũ
        prefix = Path(self.root) / "usr"
        lau = prefix / "bin" / "claude-profile-manager"
        lau.parent.mkdir(parents=True)
        lau.write_text("#!/bin/sh\n")
        lau.chmod(0o755)
        (prefix / "share/applications").mkdir(parents=True)
        (prefix / "share/applications" / integration.APP_DESKTOP_NAME).write_text("[Desktop Entry]\n")
        old = integration.LAUNCHER
        integration.LAUNCHER = str(lau)
        try:
            self.assertEqual(integration.install_kind(self.s), "system")
            integration.install(self.s)
            self.assertFalse(Path(integration.user_command_path(self.s)).exists())
            self.assertFalse(Path(integration.user_menu_path(self.s)).exists())
            self.assertFalse(Path(integration.user_icon_path(self.s)).exists())
            disp = Path(integration.dispatcher_path(self.s)).read_text()
            self.assertIn(f"Exec={lau} --dispatch %u", disp)
            st = integration.status(self.s)
            self.assertTrue(st["command"] and st["menu"] and st["dispatcher"])
        finally:
            integration.LAUNCHER = old


class ProcessTests(unittest.TestCase):
    def test_cmdline_rewritten_by_electron_is_split(self):
        from unittest import mock
        raw = b"/usr/lib/claude-desktop/claude-desktop --user-data-dir=/home/u/.claude-dummy/x --type=renderer"
        with mock.patch("builtins.open", mock.mock_open(read_data=raw)):
            args = processes._cmdline(1)
        self.assertIn("--user-data-dir=/home/u/.claude-dummy/x", args)
        self.assertTrue(processes._matches_flags(args, "/home/u/.claude-dummy/x"))
        self.assertFalse(processes._matches_flags(args, "/home/u/.claude-dummy/xy"))

    def test_cli_sessions_not_counted_as_desktop(self):
        import shutil
        import subprocess
        import time
        with tempfile.TemporaryDirectory() as t:
            d = os.path.join(t, "prof")
            binary = os.path.join(d, "claude-code", "2.1", "abc", "claude")
            os.makedirs(os.path.dirname(binary))
            shutil.copy2(shutil.which("sleep"), binary)
            env = {"PATH": "/usr/bin:/bin"}
            desk = subprocess.Popen([binary, "30"], env=env)
            cli = subprocess.Popen([binary, "30"], env={**env, cli_auth.PROFILE_ENV: "other"})
            try:
                time.sleep(0.3)
                pids = processes.find_pids(d)
                self.assertIn(desk.pid, pids)
                self.assertNotIn(cli.pid, pids)
            finally:
                desk.kill()
                cli.kill()
                desk.wait()
                cli.wait()

    def test_matches(self):
        d = "/home/u/.claude-dummy/tudv"
        self.assertTrue(processes._matches(["/usr/lib/x/electron", f"--user-data-dir={d}"], d))
        self.assertTrue(processes._matches([f"{d}/claude-code/2.1/abc/claude", "--x"], d))
        self.assertFalse(processes._matches(["/usr/lib/x/electron", f"--user-data-dir={d}2"], d))
        self.assertFalse(processes._matches(["bash"], d))


if __name__ == "__main__":
    unittest.main()
