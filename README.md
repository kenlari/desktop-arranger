# Desktop Arranger

[![tests](https://github.com/kenlari/desktop-arranger/actions/workflows/tests.yml/badge.svg)](https://github.com/kenlari/desktop-arranger/actions/workflows/tests.yml)

A small, dependency-free command line tool that turns a messy desktop into a tidy set of folders. It groups loose files **by type**, then **by project**, and it can tidy existing folders too.

```text
Desktop/                          Desktop/
├── ISENKOR logo.png              ├── Images/
├── NTB countdown.pdf             │   ├── ISENKOR/ISENKOR logo.png
├── Premiere project.prproj   →   │   └── NTB Countdown/NTB countdown.pdf
├── report.pdf                    ├── Design & Video Projects/Premiere project.prproj
├── GSA PHOTOS/                   ├── Documents/report.pdf
└── Chrome.lnk                    ├── Folders/GSA/GSA PHOTOS/
                                  └── Chrome.lnk stays on the desktop
```

## Features

- **Preview by default** — nothing moves until you pass `--apply`.
- **Type + project grouping** — extensions decide the category; keywords decide the project subfolder.
- **Files and folders** — existing folders are grouped too; use `--files-only` to leave them alone.
- **Shortcuts stay put** — `.lnk` and `.url` files are skipped by default; use `--include-shortcuts` to group them.
- **Desktop icons get sorted** — on Windows, the GUI can arrange the visible icons into a neat alphabetical grid (shortcuts included) after the moves.
- **Undo** — every applied run is journaled; `--undo` restores the previous layout.
- **Conflict-safe** — existing destinations are skipped (or renamed with `--on-conflict rename`); nothing is overwritten.
- **Re-runnable** — folders created by the tool are recognized and left alone on later runs.
- **Configurable** — plain JSON rules for categories, ignore patterns, and projects.
- **Portable** — Windows, macOS, and Linux; Python 3.10+, no third-party packages.

## Quick start

```bash
# From a checkout
python -m pip install -e .

# Preview your desktop
desktop-arranger

# Or without installing
python -m desktop_arranger
```

The tool targets your Desktop folder automatically (including the common OneDrive Desktop redirect). Pass a path to organize somewhere else:

```bash
python -m desktop_arranger ~/Desktop
```

## Desktop button (GUI)

Prefer clicking a button? Launch the animated window:

```bash
desktop-arranger-gui
# or, without installing:
python -m desktop_arranger.gui
```

On Windows there is also a **Desktop Arranger** shortcut on the desktop. It opens a window showing the planned groups; click the glowing **Arrange my desktop** button, review the confirmation, and the files move with a progress animation. With **Arrange desktop icons** checked (on by default on Windows), the icons left on the desktop — including shortcuts — are then sorted into a tidy alphabetical grid. **↩ Undo last arrange** puts the files back — use it only if you want them restored to the desktop. Undo restores files, not icon positions.

The window has four options: *Leave folders where they are*, *Rename duplicates*, *Skip shortcuts* (on by default), and *Arrange desktop icons* (Windows only, on by default). You can also browse to a different folder.

## Usage

| Command | What it does |
| --- | --- |
| `desktop-arranger-gui` | Open the animated button window |
| `desktop-arranger` | Dry run on your desktop — shows every planned move |
| `desktop-arranger --apply` | Perform the moves and write an undo journal |
| `desktop-arranger --undo` | Restore the most recent applied run |
| `desktop-arranger --files-only --apply` | Organize loose files, leave folders where they are |
| `desktop-arranger` / `--skip-shortcuts` | Leave `.lnk` and `.url` shortcuts where they are (default) |
| `desktop-arranger --include-shortcuts --apply` | Also group shortcuts into `Shortcuts/` |
| `desktop-arranger --apply --arrange-icons` | Also sort the Windows desktop icons into a grid |
| `desktop-arranger --on-conflict rename --apply` | Give duplicates a `(2)`, `(3)`, … suffix |
| `desktop-arranger --config my-rules.json` | Use your own rules |
| `desktop-arranger --json` | Machine-readable plan (great for scripts) |
| `desktop-arranger --undo --journal path/to/run.json` | Undo a specific run |

Run `desktop-arranger --help` for the full list.

### Example preview

```text
desktop-arranger 1.0.0 — DRY RUN (nothing was moved)
Target: C:\Users\you\Desktop

  ITEM                                     GROUP                          DESTINATION
  ---------------------------------------- ------------------------------ ----------------------------------------
  ISENKOR LOGO.png                         Images/ISENKOR                 Images/ISENKOR/ISENKOR LOGO.png
  NTB countdown_1.png                      Images/NTB Countdown           Images/NTB Countdown/NTB countdown_1.png
  FINANCIALS.prproj                        Design & Video Projects/...    Design & Video Projects/Financials/...
  GSA PHOTOS                               Folders/GSA                    Folders/GSA/GSA PHOTOS

Planned moves: 78
Skipped: 5 (hidden: 3, already organized: 2)

Run with --apply to move items, or --undo to reverse a previous run.
```

## How grouping works

For each item at the **top level** of the target folder:

1. **Ignore** hidden files, links/junctions, shortcuts (unless opted in), and names matching the rules' `ignore` patterns.
2. **Classify** by extension into a category (`Images`, `Video`, `Documents`, `Design & Video Projects`, `Shortcuts`, …). Folders go into `Folders`.
3. **Detect a project** by matching keywords from the rules against the item name. The longest matching keyword wins.
4. **Move** to `<target>/<category>/<project>/<name>`, or `<target>/<category>/<name>` when no project matches.

Folders the tool created are skipped on later runs, either because their name is a category name or because they contain the hidden `.desktop-arranger.json` marker.

## Custom rules

Copy the bundled defaults and edit them:

```bash
python -c "from desktop_arranger.rules import DEFAULT_RULES_PATH; print(DEFAULT_RULES_PATH)"
```

Rules are JSON:

```json
{
  "version": 1,
  "directories_category": "Folders",
  "uncategorized_category": "Other",
  "managed_marker": ".desktop-arranger.json",
  "ignore": ["desktop.ini", "~$*", "*.tmp"],
  "categories": [
    { "name": "Images", "extensions": [".png", ".jpg", ".webp"] },
    { "name": "Documents", "extensions": [".pdf", ".docx"] }
  ],
  "projects": [
    { "name": "ISENKOR", "keywords": ["isenkor"] },
    { "name": "NTB Countdown", "keywords": ["ntb countdown", "ntb"] }
  ]
}
```

Notes:

- Extensions are case-insensitive; `.PNG` and `.png` behave the same.
- Keywords are case-insensitive and match `ntb_countdown`, `ntb-countdown`, and `NTB Countdown` alike.
- A project name cannot contain `\` or `/` and cannot duplicate a category name.
- Items with no matching extension go to `uncategorized_category`.
- See [`examples/custom_rules.json`](examples/custom_rules.json) for a fuller example.

The bundled rules include project keywords taken from one very messy real desktop. Replace them with your own — that is the main thing you will want to customize.

## Safety

- Preview is the default, so you always see the plan before anything moves.
- A journal is written **before** the first move and updated after each successful move, so a failed run can still be undone.
- Files are never overwritten: a conflicting destination is skipped or renamed.
- Symlinks, junctions, and desktop shortcuts are skipped (no chasing links into other folders). Shortcuts can be included explicitly if you want them grouped.
- Undo refuses paths outside the recorded target folder.
- Missing dependencies/lock files stay put; they are matched by the `ignore` patterns.

## Development

```bash
python -m pip install -e .
python -m unittest discover -s tests -v
```

No third-party packages are required to run or test the tool.

## Put it on GitHub

```bash
git init
git add .
git commit -m "Initial release of Desktop Arranger"
git remote add origin https://github.com/<your-username>/desktop-arranger.git
git branch -M main
git push -u origin main
```

Then create the repository on GitHub (or use `gh repo create desktop-arranger --public --source=. --push`).

## License

MIT — see [LICENSE](LICENSE).
