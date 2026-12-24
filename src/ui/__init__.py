"""Giao diện GTK4 + libadwaita."""
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")

from gi.repository import Adw  # noqa: E402


def _plain_text_rows() -> None:
    """Row của libadwaita mặc định hiểu title/subtitle là Pango markup; tên profile, đường dẫn
    hay chuỗi như 'claude-<tên>' sẽ vỡ hiển thị. Mặc định tắt markup cho mọi row."""
    for cls in (Adw.ActionRow, Adw.SwitchRow, Adw.ComboRow, Adw.EntryRow, Adw.PasswordEntryRow,
                Adw.ExpanderRow, Adw.SpinRow):
        if getattr(cls, "_cpm_plain", False):
            continue
        orig = cls.__init__

        def init(self, *args, __orig=orig, **kwargs):
            kwargs.setdefault("use_markup", False)
            __orig(self, *args, **kwargs)

        cls.__init__ = init
        cls._cpm_plain = True


_plain_text_rows()
