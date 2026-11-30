"""A small animated Tkinter GUI for Desktop Arranger.

No third-party packages: Tkinter ships with CPython. The heavy work still goes
through the same planner used by the CLI, on a background thread, so the
animation keeps running while files are being moved.
"""

from __future__ import annotations

import math
import os
import queue
import threading
import time
import tkinter as tk
from collections import Counter
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import __version__
from .cli import default_desktop, default_journal_dir, latest_journal
from .desktop_icons import arrange_desktop_icons
from .planner import Plan, apply_plan, build_plan, undo
from .rules import ConfigError, Rules

BG = "#0E1320"
CARD = "#171E30"
CARD_BORDER = "#26314B"
TEXT = "#EDF2FF"
MUTED = "#9AA8C7"
ACCENT = "#6C5CE7"
ACCENT_2 = "#A06BFF"
SUCCESS = "#3DDC97"
WARN = "#FFB454"
DANGER = "#FF6B81"


def _mix(first: str, second: str, amount: float) -> str:
    a = [int(first[i : i + 2], 16) for i in (1, 3, 5)]
    b = [int(second[i : i + 2], 16) for i in (1, 3, 5)]
    return "#%02X%02X%02X" % tuple(round(x + (y - x) * amount) for x, y in zip(a, b))


def _rounded_points(x0: float, y0: float, x1: float, y1: float, radius: float) -> list[float]:
    points: list[float] = []
    corners = [
        (x1 - radius, y0 + radius, -90),
        (x1 - radius, y1 - radius, 0),
        (x0 + radius, y1 - radius, 90),
        (x0 + radius, y0 + radius, 180),
    ]
    for cx, cy, start in corners:
        for step in range(9):
            angle = math.radians(start + step * 11.25)
            points.extend((cx + radius * math.cos(angle), cy + radius * math.sin(angle)))
    return points


class AnimatedButton(tk.Canvas):
    """A rounded, breathing gradient button with hover and press feedback."""

    def __init__(
        self,
        master: tk.Misc,
        text: str,
        command,
        *,
        width: int = 480,
        height: int = 76,
    ) -> None:
        super().__init__(
            master,
            width=width,
            height=height,
            bg=BG,
            highlightthickness=0,
        )
        self._command = command
        self._text = text
        self._phase = 0.0
        self._hover = False
        self._pressed = False
        self._alive = True
        self._disabled = False

        self.bind("<Enter>", lambda _event: self._set_hover(True))
        self.bind("<Leave>", lambda _event: self._set_hover(False))
        self.bind("<ButtonPress-1>", lambda _event: self._set_pressed(True))
        self.bind("<ButtonRelease-1>", self._release)
        self._animate()

    def _set_hover(self, value: bool) -> None:
        self._hover = value
        self._draw()

    def _set_pressed(self, value: bool) -> None:
        self._pressed = value
        self._draw()

    def _release(self, _event) -> None:
        if not self._pressed:
            return
        self._pressed = False
        self._draw()
        if not self._disabled:
            self._command()

    def set_text(self, text: str) -> None:
        self._text = text
        self._draw()

    def set_disabled(self, disabled: bool) -> None:
        self._disabled = disabled
        self._draw()

    def _animate(self) -> None:
        if not self._alive:
            return
        self._phase += 0.055
        self._draw()
        try:
            self.after(45, self._animate)
        except tk.TclError:
            self._alive = False

    def _draw(self) -> None:
        try:
            if not self.winfo_exists():
                self._alive = False
                return
            width = max(self.winfo_width(), int(str(self["width"])))
            height = max(self.winfo_height(), int(str(self["height"])))
        except tk.TclError:
            self._alive = False
            return

        self.delete("all")
        inset = 7
        x0, y0 = inset, inset
        x1, y1 = width - inset, height - inset

        pulse = (math.sin(self._phase) + 1) / 2
        glow_colors = [ACCENT, _mix(ACCENT, ACCENT_2, pulse), ACCENT_2]
        for index, color in enumerate(glow_colors):
            spread = 7 - index * 2
            self.create_polygon(
                _rounded_points(x0 - spread, y0 - spread, x1 + spread, y1 + spread, 24 + spread),
                outline=color,
                width=2,
                smooth=True,
            )

        if self._disabled:
            fill = _mix(CARD, CARD_BORDER, 0.6)
        else:
            fill = _mix(ACCENT, ACCENT_2, pulse)
            if self._hover:
                fill = _mix(fill, "#FFFFFF", 0.16)
            if self._pressed:
                fill = _mix(fill, "#000000", 0.18)

        self.create_polygon(
            _rounded_points(x0, y0, x1, y1, 22),
            fill=fill,
            outline="",
            smooth=True,
        )
        offset = 1 if self._pressed else 0
        center_x, center_y = width / 2, height / 2 + offset
        self.create_text(
            center_x + 1,
            center_y + 2,
            text=self._text,
            fill="#241A55",
            font=("Segoe UI", 17, "bold"),
        )
        self.create_text(
            center_x,
            center_y,
            text=self._text,
            fill="#FFFFFF",
            font=("Segoe UI", 17, "bold"),
        )


class ConfirmDialog(tk.Toplevel):
    def __init__(
        self,
        parent: tk.Tk,
        plan: Plan,
        files_only: bool,
        skip_shortcuts: bool,
        arrange_icons: bool,
    ) -> None:
        super().__init__(parent)
        self.result = False
        self.title("Ready to arrange?")
        self.configure(bg=BG)
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()

        width, height = 500, 450
        x = max(0, (parent.winfo_screenwidth() - width) // 2)
        y = max(0, (parent.winfo_screenheight() - height) // 2 - 20)
        self.geometry(f"{width}x{height}+{x}+{y}")
        self.lift()
        self.attributes("-topmost", True)

        tk.Label(
            self,
            text="Ready to arrange your desktop?",
            bg=BG,
            fg=TEXT,
            font=("Segoe UI", 16, "bold"),
        ).pack(side="top", anchor="w", padx=24, pady=(24, 6))
        tk.Label(
            self,
            text=f"{len(plan.moves)} item(s) will be moved. Nothing is overwritten.",
            bg=BG,
            fg=MUTED,
            font=("Segoe UI", 11),
        ).pack(side="top", anchor="w", padx=24, pady=(0, 14))

        # Reserve the bottom rows first. If the list is allowed to expand
        # before these are packed, Tk squashes the buttons to 1x1 pixels.
        folder_note = (
            "Folders will stay where they are."
            if files_only
            else "Existing folders will be grouped too."
        )
        shortcut_note = (
            "Shortcuts will stay where they are." if skip_shortcuts else "Shortcuts will be grouped too."
        )
        icon_note = (
            "Desktop icons will be sorted into a neat grid afterwards."
            if arrange_icons
            else "Desktop icon positions will not change."
        )
        note = f"{folder_note} {shortcut_note} {icon_note}"
        tk.Label(
            self,
            text=note,
            bg=BG,
            fg=WARN,
            font=("Segoe UI", 9),
            wraplength=450,
            justify="left",
        ).pack(side="bottom", anchor="w", padx=24, pady=(2, 4))

        actions = tk.Frame(self, bg=BG)
        actions.pack(side="bottom", fill="x", padx=24, pady=(8, 22))
        ttk.Button(actions, text="Cancel", command=self.destroy).pack(side="right")
        tk.Button(
            actions,
            text="Arrange now",
            command=self._confirm,
            bg=ACCENT,
            fg="#FFFFFF",
            activebackground=ACCENT_2,
            activeforeground="#FFFFFF",
            relief="flat",
            font=("Segoe UI", 11, "bold"),
            padx=20,
            pady=9,
        ).pack(side="right", padx=(0, 10))

        groups = Counter(
            move.category if not move.project else f"{move.category}/{move.project}"
            for move in plan.moves
        )
        box = tk.Frame(self, bg=CARD, highlightbackground=CARD_BORDER, highlightthickness=1)
        box.pack(side="top", fill="both", expand=True, padx=24, pady=4)
        for group, count in groups.most_common(7):
            row = tk.Frame(box, bg=CARD)
            row.pack(fill="x", padx=14, pady=5)
            tk.Label(row, text=group, bg=CARD, fg=TEXT, font=("Segoe UI", 10), anchor="w").pack(side="left")
            tk.Label(row, text=str(count), bg=CARD, fg=ACCENT_2, font=("Segoe UI", 10, "bold")).pack(side="right")
        if len(groups) > 7:
            tk.Label(
                box,
                text=f"+ {len(groups) - 7} more groups",
                bg=CARD,
                fg=MUTED,
                font=("Segoe UI", 9),
            ).pack(anchor="w", padx=14, pady=(0, 10))
        self.bind("<Escape>", lambda _event: self.destroy())

    def _confirm(self) -> None:
        self.result = True
        self.destroy()


class App:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title(f"Desktop Arranger {__version__}")
        self.root.configure(bg=BG)
        self.root.geometry("620x640+180+100")
        self.root.minsize(620, 640)

        self.messages: queue.Queue[tuple[str, object]] = queue.Queue()
        self.busy = False
        self._progress_target = 0.0
        self._progress_value = 0.0
        self._progress_started = 0.0
        self.files_only = tk.BooleanVar(value=False)
        self.rename_duplicates = tk.BooleanVar(value=False)
        self.skip_shortcuts = tk.BooleanVar(value=True)
        self.arrange_icons = tk.BooleanVar(value=os.name == "nt")
        self.folder = tk.StringVar(value=str(default_desktop()))
        self.plan: Plan | None = None

        self._style()
        self._build()
        self.root.after(120, self._refresh)
        self.root.after(90, self._drain)

    def _style(self) -> None:
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("TButton", background=CARD, foreground=TEXT, borderwidth=0, padding=8)
        style.map("TButton", background=[("active", CARD_BORDER)])
        style.configure("TCheckbutton", background=CARD, foreground=TEXT)
        style.map(
            "TCheckbutton",
            background=[("active", CARD)],
            foreground=[("active", TEXT)],
        )
        style.configure("Accent.Horizontal.TProgressbar", troughcolor=CARD, background=ACCENT_2, borderwidth=0)
        style.configure("Danger.TButton", foreground=DANGER)
        style.map("Danger.TButton", foreground=[("active", "#FF8A9B")])

    def _build(self) -> None:
        header = tk.Frame(self.root, bg=BG)
        header.pack(fill="x", padx=30, pady=(26, 8))
        tk.Label(
            header,
            text="Desktop Arranger",
            bg=BG,
            fg=TEXT,
            font=("Segoe UI", 24, "bold"),
        ).pack(anchor="w")
        tk.Label(
            header,
            text="Type + project grouping, with preview and one-click undo.",
            bg=BG,
            fg=MUTED,
            font=("Segoe UI", 11),
        ).pack(anchor="w", pady=(4, 0))

        folder_card = tk.Frame(
            self.root, bg=CARD, highlightbackground=CARD_BORDER, highlightthickness=1
        )
        folder_card.pack(fill="x", padx=30, pady=(14, 10))
        tk.Label(
            folder_card, text="FOLDER", bg=CARD, fg=MUTED, font=("Segoe UI", 8, "bold")
        ).pack(anchor="w", padx=14, pady=(10, 0))
        row = tk.Frame(folder_card, bg=CARD)
        row.pack(fill="x", padx=14, pady=(2, 12))
        tk.Entry(
            row,
            textvariable=self.folder,
            bg=CARD,
            fg=TEXT,
            insertbackground=TEXT,
            relief="flat",
            font=("Segoe UI", 10),
        ).pack(side="left", fill="x", expand=True, ipady=4)
        ttk.Button(row, text="Browse…", command=self._browse).pack(side="left", padx=(8, 0))

        stats = tk.Frame(self.root, bg=BG)
        stats.pack(fill="x", padx=30, pady=(6, 10))
        self.stat_labels: dict[str, tk.Label] = {}
        for key, title, color in (
            ("items", "ON DESKTOP", TEXT),
            ("moves", "TO ORGANIZE", ACCENT_2),
            ("skipped", "SKIPPED", WARN),
        ):
            card = tk.Frame(stats, bg=CARD, highlightbackground=CARD_BORDER, highlightthickness=1)
            card.pack(side="left", fill="x", expand=True, padx=(0, 8) if key != "skipped" else 0)
            tk.Label(card, text=title, bg=CARD, fg=MUTED, font=("Segoe UI", 8, "bold")).pack(
                anchor="w", padx=12, pady=(10, 0)
            )
            label = tk.Label(card, text="—", bg=CARD, fg=color, font=("Segoe UI", 20, "bold"))
            label.pack(anchor="w", padx=12, pady=(0, 10))
            self.stat_labels[key] = label

        self.button = AnimatedButton(
            self.root,
            "✨  Arrange my desktop",
            self._on_arrange,
            width=560,
            height=76,
        )
        self.button.pack(padx=30, pady=(4, 6))

        self.progress = ttk.Progressbar(
            self.root,
            style="Accent.Horizontal.TProgressbar",
            mode="determinate",
            maximum=100,
            value=0,
            length=560,
        )
        self.progress.pack(padx=30, pady=(0, 10), fill="x")

        options = tk.Frame(self.root, bg=BG)
        options.pack(fill="x", padx=30, pady=(2, 6))
        first_row = tk.Frame(options, bg=BG)
        first_row.pack(fill="x")
        second_row = tk.Frame(options, bg=BG)
        second_row.pack(fill="x", pady=(5, 0))
        ttk.Checkbutton(
            first_row, text="Leave folders where they are", variable=self.files_only,
            command=self._refresh,
        ).pack(side="left")
        ttk.Checkbutton(
            first_row, text="Rename duplicates", variable=self.rename_duplicates,
            command=self._refresh,
        ).pack(side="left", padx=(16, 0))
        ttk.Checkbutton(
            second_row, text="Skip shortcuts", variable=self.skip_shortcuts,
            command=self._refresh,
        ).pack(side="left")
        ttk.Checkbutton(
            second_row,
            text="Arrange desktop icons",
            variable=self.arrange_icons,
            state="normal" if os.name == "nt" else "disabled",
        ).pack(side="left", padx=(16, 0))

        # Reserve the footer before the expanding preview list. Packing the
        # list first lets Tk collapse these controls to 1x1 pixels.
        footer = tk.Frame(self.root, bg=BG)
        footer.pack(side="bottom", fill="x", padx=30, pady=(0, 22))
        self.status = tk.Label(
            footer,
            text="Previewing…",
            bg=BG,
            fg=MUTED,
            font=("Segoe UI", 9),
            wraplength=300,
            justify="left",
        )
        self.status.pack(side="left", anchor="w")
        ttk.Button(
            footer,
            text="↩ Undo last arrange",
            style="Danger.TButton",
            command=self._on_undo,
        ).pack(side="right")
        ttk.Button(footer, text="Refresh", command=self._refresh).pack(side="right", padx=(0, 8))

        list_card = tk.Frame(
            self.root, bg=CARD, highlightbackground=CARD_BORDER, highlightthickness=1
        )
        list_card.pack(side="top", fill="both", expand=True, padx=30, pady=(4, 8))
        self.detail = tk.Text(
            list_card,
            bg=CARD,
            fg=TEXT,
            relief="flat",
            font=("Consolas", 10),
            height=8,
            wrap="none",
        )
        self.detail.pack(fill="both", expand=True, padx=10, pady=10)
        self.detail.configure(state="disabled")

    def _browse(self) -> None:
        chosen = filedialog.askdirectory(initialdir=self.folder.get() or None)
        if chosen:
            self.folder.set(chosen)
            self._refresh()

    def _current_rules(self) -> Rules | None:
        try:
            return Rules.load()
        except ConfigError as exc:
            self._set_status(f"Rules error: {exc}", DANGER)
            return None

    def _refresh(self, keep_status: bool = False) -> None:
        if self.busy:
            return
        rules = self._current_rules()
        if rules is None:
            return
        target = Path(self.folder.get()).expanduser()
        if not target.is_dir():
            self._set_status("That folder does not exist.", DANGER)
            return
        try:
            self.plan = build_plan(
                target,
                rules,
                include_folders=not self.files_only.get(),
                on_conflict="rename" if self.rename_duplicates.get() else "skip",
                skip_shortcuts=self.skip_shortcuts.get(),
            )
        except ValueError as exc:
            self._set_status(str(exc), DANGER)
            return

        self.stat_labels["items"].configure(text=str(len(list(target.iterdir()))))
        self.stat_labels["moves"].configure(text=str(len(self.plan.moves)))
        self.stat_labels["skipped"].configure(text=str(len(self.plan.skipped)))
        self._render_plan(self.plan)
        if not keep_status:
            self._set_status("Preview ready — click the button when you're happy.", MUTED)

    def _render_plan(self, plan: Plan) -> None:
        groups = Counter(
            f"{move.category}/{move.project}" if move.project else move.category
            for move in plan.moves
        )
        lines = [f"{'GROUP':<44} ITEMS", "-" * 54]
        lines.extend(f"{group:<44} {count}" for group, count in groups.most_common())
        if not groups:
            lines.append("Nothing to organize here.")
        elif plan.skipped:
            lines.extend(("", f"{len(plan.skipped)} item(s) skipped (hidden, links, or conflicts)."))
        self.detail.configure(state="normal")
        self.detail.delete("1.0", "end")
        self.detail.insert("1.0", "\n".join(lines))
        self.detail.configure(state="disabled")

    def _set_status(self, text: str, color: str = MUTED) -> None:
        self.status.configure(text=text, fg=color)

    def _set_busy(self, busy: bool, label: str = "✨  Arrange my desktop") -> None:
        self.busy = busy
        self.button.set_disabled(busy)
        self.button.set_text("⚙️  Getting ready…" if busy else label)
        if busy:
            self._progress_target = 0.0
            self._progress_value = 0.0
            self._progress_started = time.monotonic()
            self.progress["value"] = 0

    def _animate_progress(self) -> None:
        """Tween the bar so fast runs still show a visible animation."""
        if self.busy:
            elapsed = (time.monotonic() - self._progress_started) * 1000
            # Never let the bar finish in under ~1 second, even for tiny plans.
            floor = min(100.0, elapsed / 11.0)
            target = min(self._progress_target, floor)
        else:
            target = self._progress_target

        value = self._progress_value + (target - self._progress_value) * 0.26
        if abs(target - value) < 0.4:
            value = target
        self._progress_value = value
        self.progress["value"] = value

    def _on_arrange(self) -> None:
        if self.busy:
            return
        self._refresh()
        if self.plan is None:
            return
        if not self.plan.moves:
            messagebox.showinfo("Desktop Arranger", "Nothing to organize — your desktop is already tidy.")
            return
        dialog = ConfirmDialog(
            self.root,
            self.plan,
            self.files_only.get(),
            self.skip_shortcuts.get(),
            self.arrange_icons.get(),
        )
        self.root.wait_window(dialog)
        if not dialog.result:
            self._set_status("Cancelled — nothing was moved.", WARN)
            return
        plan = self.plan
        rules = self._current_rules()
        if rules is None:
            return
        self._set_busy(True)
        self._set_status("Arranging your desktop…", ACCENT_2)
        threading.Thread(
            target=self._apply_worker,
            args=(plan, rules, self.arrange_icons.get()),
            daemon=True,
        ).start()

    def _apply_worker(self, plan: Plan, rules: Rules, arrange_icons: bool) -> None:
        try:
            journal_dir = default_journal_dir()
            journal_dir.mkdir(parents=True, exist_ok=True)
            from datetime import datetime

            journal = journal_dir / (datetime.now().strftime("%Y%m%d-%H%M%S") + ".json")
            def report(done: int, total: int, move) -> None:
                self.messages.put(("progress", (done, total, Path(move.source).name)))

            result = apply_plan(
                plan,
                journal,
                rules_source="Desktop Arranger GUI",
                marker=rules.managed_marker,
                on_progress=report,
            )
            if result.ok:
                icon_status = None
                if arrange_icons:
                    self.messages.put(("icon-status", "Sorting desktop icons…"))
                    icon_status = arrange_desktop_icons()
                self.messages.put(("applied", (result, icon_status)))
            else:
                self.messages.put(("error", result.error or "Unknown error"))
        except Exception as exc:  # noqa: BLE001 - report any failure in the UI thread
            self.messages.put(("error", str(exc)))

    def _on_undo(self) -> None:
        if self.busy:
            return
        journal = latest_journal(Path(self.folder.get()).expanduser())
        if journal is None:
            messagebox.showinfo("Desktop Arranger", "No previous run to undo for this folder.")
            return
        if not messagebox.askyesno(
            "Undo last arrange",
            "Restore everything from the last arrange?\n\n"
            "The files will go back to the desktop and the organized layout "
            "from that run will be removed.",
        ):
            return
        self._set_busy(True)
        self.button.set_text("↩️  Undoing…")
        self._set_status("Restoring your desktop…", WARN)
        threading.Thread(target=self._undo_worker, args=(journal,), daemon=True).start()

    def _undo_worker(self, journal: Path) -> None:
        try:
            def report(done: int, total: int, name: str) -> None:
                self.messages.put(("undo-progress", (done, total, name)))

            result = undo(journal, on_progress=report)
            self.messages.put(("undone", result))
        except Exception as exc:  # noqa: BLE001
            self.messages.put(("error", str(exc)))

    def _drain(self) -> None:
        try:
            while True:
                kind, payload = self.messages.get_nowait()
                if kind == "progress":
                    done, total, name = payload
                    self._progress_target = 100.0 * done / max(total, 1)
                    self.button.set_text(f"⚙️  Moving {done}/{total}…")
                    self._set_status(f"Moving {done} of {total} — {name}", ACCENT_2)
                elif kind == "undo-progress":
                    done, total, name = payload
                    self._progress_target = 100.0 * done / max(total, 1)
                    self.button.set_text(f"↩️  Restoring {done}/{total}…")
                    self._set_status(f"Restoring {done} of {total} — {name}", WARN)
                elif kind == "icon-status":
                    self.button.set_text("✨  Sorting icons…")
                    self._set_status(str(payload), ACCENT_2)
                elif kind == "applied":
                    result, icon_status = payload
                    self._progress_target = 100.0
                    self._set_busy(False, "✅  Desktop arranged")
                    status = (
                        f"Arranged {len(result.moved)} item(s). Undo would restore them — "
                        "only click it if you want them back."
                    )
                    icons_ok = True
                    if icon_status is not None:
                        icons_ok, icon_message = icon_status
                        status = (
                            f"{status} {icon_message}"
                            if icons_ok
                            else f"{status} Note: {icon_message}"
                        )
                    self._set_status(status, SUCCESS if icons_ok else WARN)
                    self.root.after(2000, lambda: self.button.set_text("✨  Arrange my desktop"))
                    self._refresh(keep_status=True)
                elif kind == "undone":
                    result = payload
                    self._progress_target = 100.0
                    self._set_busy(False, "↩️  Restored")
                    if result.error:
                        self._set_status(result.error, DANGER)
                    elif result.problems:
                        self._set_status(
                            f"Restored {len(result.restored)}; {len(result.problems)} problem(s).",
                            WARN,
                        )
                    else:
                        self._set_status(
                            f"Restored {len(result.restored)} item(s). "
                            "Your desktop is back to its previous layout.",
                            SUCCESS,
                        )
                    self.root.after(2000, lambda: self.button.set_text("✨  Arrange my desktop"))
                    self._refresh(keep_status=True)
                elif kind == "error":
                    self._progress_target = 0.0
                    self._set_busy(False)
                    self._set_status(str(payload), DANGER)
        except queue.Empty:
            pass
        self._animate_progress()
        self.root.after(60, self._drain)


def main() -> None:
    root = tk.Tk()
    try:
        root.call("tk", "scaling", 1.15)
    except tk.TclError:
        pass
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
