# EDF SGO Editor (4.1 and 5)

A local editor for Earth Defense Force 4.1 and EDF 5 `.SGO` data files. It reads and writes SGO directly (no sgott/JSON step) and runs in your browser.

## Beta downloads

Open [Releases](https://github.com/Cryswar/EDF-SGO-Editor/releases) and expand **Assets** under the newest beta.

- **Windows** — choose the ZIP ending in **Windows-x64.zip**. Extract everything together and run the launcher for your game. Python is included.
- **Linux or macOS** — choose **Source.zip** and follow the instructions below. Use Python 3.8 or later. No pip packages are required.
- **Feedback** — [open an issue](https://github.com/Cryswar/EDF-SGO-Editor/issues/new) with the version, OS, game, expected result and steps to reproduce. Remove personal paths from logs and leave game files out of reports.


## Linux and macOS (experimental)

Use the **Source ZIP**. Extract the entire folder, then open a terminal there. You need Python 3.8 or later and a browser. The editor runs directly on the host OS and reads the Windows game files. It does not install the game, Proton, Wine or a mod loader.

| Platform | EDF 4.1 | EDF 5 |
|---|---|---|
| Linux (including Steam Deck Desktop Mode) | `sh "EDF 4.1 Editor.sh"` | `sh "EDF 5 Editor.sh"` |
| macOS | `sh "EDF 4.1 Editor.command"` | `sh "EDF 5 Editor.command"` |
| Either platform | `python3 launcher.py EDF41` | `python3 launcher.py EDF5` |

The shell commands work even when extraction drops executable permissions. On macOS you can also double-click an executable .command file. Set PYTHON to the Python executable path to override python3. Keep the terminal open and press Ctrl+C to stop the editor. If no browser opens, use the local URL printed in the terminal.

Linux discovery checks standard Steam, Flatpak and Snap locations and follows libraryfolders.vdf to other drives. macOS discovery starts in ~/Library/Application Support/Steam. For Wine, CrossOver, copied installations or custom libraries, use `python3 launcher.py EDF5 --browse` (or EDF41). Choose the actual game folder containing Root.cpk and EDF5.exe or EDF41.exe. The editor remembers it. Without Tk or a graphical display, enter the full path in the terminal. For hidden folders you can also set `SGOEDITOR_GAME="/full/path/to/game"` before the command.

Check **Settings** for the output folder before saving. The game needs its own compatible mod loader to use edits. The winmm.dll check is a hint only. If the editor reports duplicate names differing only in case, back up both and reconcile the duplicate paths before editing.

## Getting started on Windows

1. Extract the entire ZIP to a new folder. Keep EDFEditor.exe and its _internal folder together. The Windows x64 build includes Python. The source ZIP needs Python 3.8 or newer with the standard library, including Tk for the folder dialog. No pip packages are needed to run it.
2. Double-click **EDF 4.1 Editor.bat** or **EDF 5 Editor.bat**. If Steam discovery fails, select the folder with the game executable and Root.cpk. Keep the console open while editing. Close it to stop the editor.
3. **Settings** shows the active game, Mods and backup folders. To switch installations, paste the full folder path, save and restart with the same launcher. Your current session keeps the original folder.
4. Browse vanilla files without extraction. Saving creates files under Mods. Install a compatible mod loader separately to use changes in game. The winmm.dll check is a hint and cannot confirm a working loader.

Both editors can run at once. The local addresses are <http://127.0.0.1:8741/> for EDF 4.1 and <http://127.0.0.1:8742/> for EDF 5. Initial name indexing may take a while.

## Updates and backups

Extract each update to a fresh directory. Each game keeps settings, custom labels, server.log and backups in its own EDF41 or EDF5 subfolder under the following locations.

- Windows — `%LOCALAPPDATA%\EDF SGO Editor`
- Linux — `$XDG_DATA_HOME/edf-sgo-editor` or `~/.local/share/edf-sgo-editor`
- macOS — `~/Library/Application Support/EDF SGO Editor`

Existing backups and manual label edits from older versions stay in the old folders. Keep them when updating.

Before overwriting an SGO, the editor backs it up under the same relative path with a timestamp. Close the editor before restoring a backup to Mods under its original name.

## EDF 5

What is different for EDF 5:
- Files are `WEAPON\WEAPONTABLE.SGO` and `WEAPON\WEAPONTEXT.<EN|JA|CN|KR>.SGO`; categories come from CONFIG's `[id, key]` list.
- **Star upgrades.** Upgradeable stats are 6-number lists `[value, kind, slot, max★, spread, curve]`. The editor shows each one with its ★0 / ★5 / ★max values. The formula is from EDF5.exe (0x14008c8c0): `u = (stars/5)^curve`; growing stats give `value × (1 − spread + spread·u)`, shrinking stats (reload, fire interval, spread) give `value × (1 + spread − spread·u)`; integers round half up. So *value is the 5-star number*. The **Stats** card has a star slider for previewing any level.
- **Weapon text follows the weapon.** The menu numbers in WEAPONTEXT are copies of the weapon's stats (Range = AmmoSpeed × AmmoAlive, Shot Speed × 60, times ÷ 60, minimum damage × AmmoDamageReduce[0], vehicle Durability = vehicle object HP × HP multiplier, Fuel, Zoom, Shots…). The **In-game text** card shows each line as the menu will, marked ✓ in sync, ↻ updates on save, or ✎ manual (no known source; never touched). With **Update weapon text on save** ticked (default), saving a weapon rewrites those numbers in English, plus any other language file you already have in `Mods`. Each source is checked against the vanilla weapon/text pair first, so a rule is only used where it reproduces the vanilla text. All 6,400+ numeric lines in vanilla regenerate identically.
- **Summons and strikes** get an overview card at the top. Vehicle drops show the vehicle, base HP, the HP ×/damage × multipliers (with the resulting HP), fuel, call delay, credits and the vehicle's weapons. Artillery, gunship, missile and air-raid weapons show damage per shell, shell count/interval, total damage, blast radius, spread and timings. Turrets show shots, gap, range and startup. These inputs edit the same values as the full tree below.
- **Menu name and description** are edited right in the In-game text card (English row; saved with the weapon, or alone if only the text changed).
- **Cloning (new weapons).** *Clone…* on a weapon page (or *clone…* in the Weapon Table tab) makes a new weapon: a copy of the weapon file under a new name in `Mods\WEAPON`, a new WEAPONTABLE row and a new row in all four WEAPONTEXT languages, all appended at the end. Sandlot did the same for the DLC weapons, so existing rows never move. You pick the name, file/ID, in-game Lv, category and description. Stats are copied as they are. The clone is set up as a normal drop in the main game, even if the source was a starter, bonus or DLC-pack weapon. `Mods\SGOEditor_clones.json` records where each clone came from, so its text numbers keep syncing. The game ignores that file.
- **Renaming an added weapon.** *Rename…* on the page of a weapon that exists only in Mods (a clone, or one you added) changes its file name and ID together. It renames the file in `Mods\WEAPON`, updates the WEAPONTABLE row's ID and `app:/weapon/<file>.sgo` path, and moves its record in `SGOEditor_clones.json`, including the `source_file` of clones made from it. The row keeps its position. Saves store row numbers and WEAPONTEXT rows are matched by position, so both stay attached. The old file and the table are backed up first. Vanilla weapons can't be renamed. Friends playing online need the renamed files.
- **Support equipment effects.** Support items (including Wing Diver cores) get a *Support effects* card that lists their `custom_parameter` effects with names. **Use as menu stat lines** updates the English menu lines that come from those effects. It also updates a core's Charge / Flight Consumption / Boost Consumption, worked out from Energy Cost [0] and effects 208/205/201. Every other line, such as a core's star-scaled Maximum Energy, is kept as it is. The preview marks those lines "kept". Other languages are not touched.
- **Editing stat lines (EDF 5).** *Edit lines* on the In-game text card turns each stat line into its label and its text, where `$0`, `$1` … are the numbers (kept tied to the weapon), plus **del** to remove a line. Use it to drop notes like `[Only with Guide Kit]` or to rename *Full Charge Time* to *Reload Time*. A renamed line works out which weapon field it shows from the saved weapon, so its number keeps following the weapon. English only; saved with the weapon.
- **Secondary fire.** Switching `SecondaryFire_Type` to 1 (zoom) turns the parameter into the zoom number; switching to any other type (4 = dash, etc.) turns it into an empty list `[]`, the game's "none". With *Structure editing* on, numbers have a **→ empty list** button and texts a **→ list** button (wraps the text into a one-item list, e.g. a squad's single *Vehicle object*; then *+ add* copies it).
- **Weapon class card (EDF 5).** Weapons whose `custom_parameter` goes past the shared [0]–[3], or whose class has a layout in `labels.json` → `wclass`, get a *Weapon class* card at the top with each position named.
  If a weapon is switched to `Weapon_BasicShoot` but still has entries past [3] that are not a list, the card shows a crash warning with *Trim to [0]–[3]*, and saving is refused (the game crashes on mission load otherwise).
  - The game's stat-scaling blocks get their own box: an **On** switch, a checkbox for each stat it can scale, curve/floor fields, and a live preview of the strength at full, ¾, half and ¼.
  - `Weapon_PreChargeShoot` (Mag Blaster family) has **Fades as the tank empties**; untick On to remove the fade.
  - `Weapon_ChargeShoot` (lances, Pulse Machine Gun, plasma cannons) has **Scales with charge**, plus an optional empty-tank fade at [7]–[9] (*+ Add* appends it switched off).
  - Unmapped positions show as `[n] (?)`. Add other classes to `wclass` as they get mapped.
- **New summons.** When the source drops a vehicle, the clone dialog also has a **Vehicle** list: every vehicle-drop weapon in the game (Ranger railguns/EMC/helis/bikes, Air Raider tanks, helis, Nix, Depth Crawlers, Barga…). Picking one copies its whole vehicle block (vehicle, carrier, HP ×, damage ×, the vehicle's weapons, fuel) and its text lines into the clone. The cost, call delay, level and category stay from the source. Clone one base request weapon several times to get the same summon type calling different vehicles at different costs. Not yet tested in game: whether every class can call every vehicle.
- **Level and level scaling.** The Weapon card's **Lv** box edits the weapon-table level and saves with the weapon. **Level scaling** shows the level the current numbers were made for: the weapon's vanilla level, or for a clone the source's level until you scale it. **Scale stats** multiplies damage, or for a vehicle drop the vehicle's HP × and damage ×, by how much vanilla EDF 5 strengthens *the same weapon* between those two levels. The clone dialog has the same option as a checkbox (on by default). The curves were fitted on vanilla families of the same gun at different levels:
  - damage ∝ (Lv+20)^p, with p = 1.88 Ranger, 1.77 Wing Diver, 1.69 Fencer, 1.51 Air Raider;
  - vehicle HP × ∝ (Lv+40)^3.31 and damage × ∝ (Lv+40)^3.08.

 Vanilla lines still vary around the curve (median ±25%), so treat the result as a starting point. Magazine, reload, fire rate, range and cost don't follow level in vanilla and are left alone. The exception is Wing Diver energy: every vanilla Wing Diver weapon's ★5 energy cost, and every core's ★5 Max energy, is `EnergyChargeRequire` [1] × 2^(Lv ÷ 25), capped at Lv 100. So Scale stats, the clone checkbox and the Level scaling box set it from that base whenever it doesn't match the level, even when damage already matches. Cores have no damage to scale, so for them only Max energy changes. Example: the Lv 15 EF31 Nereid's HP × 1.7 scaled to Lv 70 gives 16.9, and the game's own Lv 70 Nereid S has 16.
- **Field layout**: weapons show their field groups in two stacked columns (Damage / Ammo / bullet class / Identity | Firing / Reload / Secondary / Lock-on / Visual). Change it under `_layout` in `labels.json`.
- `Ammo_CustomParameter` is labelled per bullet class (layouts in `labels.json` under `cp` / `_blocks`). Labels with (?) are guesses, usually with the vanilla value range in the tooltip. Covered: summons/strikes, turrets, missiles (index map read from EDF5.exe: guidance mode, gravity, acceleration, turn rate, top speed, homing delay, guidance time, per-missile random factors, sound), homing lasers, lasers, lightning, cluster shells, napalm, grenades, mortars, limpets/C bombs/impulses, flamethrowers, bunkers, decoys, support units, beacons, shields. Shared shapes are blocks: `barrage` (cluster sub-munitions, napalm flames) and `sound`. A layout with `"game": "EDF5"` is used for EDF 5 only.
- **Adding zoom to a weapon**: set **Secondary fire type** (`SecondaryFire_Type`) to 1. Zoom weapons store the zoom factor as a plain float in `SecondaryFire_Parameter`, while other weapons have a list there, so the editor turns the list into the float 2.0 for you; change it to the zoom you want. The menu's Zoom line ("----" → "2.0x") follows on save. ↺ revert puts the vanilla list back.
- **Changes from vanilla are purple.** For any file in `Mods` that also exists in Root.cpk (weapons, vehicles and other objects, config…), every field whose value differs from the vanilla copy gets a purple bar and label, the exact changed numbers inside lists are purple, and lists that contain a change have a purple heading. Each changed field shows `vanilla: … ↺ revert`. The file header counts them ("3 fields changed from vanilla"), and **Changed only** hides everything else. Unsaved edits stay amber.
- **Refresh**: the **↻ Refresh** button next to the file filter re-reads the Mods folder, so files you copy in by hand show up. It also runs by itself when you switch back to the editor window. If the file you have open was changed on disk, it is reloaded (or, if you have unsaved edits, the status bar tells you to press Reload).

- **Files tab**: open any SGO under `Mods\` (weapons, objects, CONFIG/PACKAGE, text tables), or a vanilla one straight from the game's `Root.cpk` (see below). The filter matches file names and weapons' English names (`limpet`, `ZER`). Fields have readable labels, tooltips (hover the ⓘ), grouping, and a summary card (weapon damage, fire rate, range, DPS; object base HP and level adjust).
- **Weapon Table tab**: every `_WEAPONTABLE` row with its English and Japanese names (from `_WEAPONTEXT`), category name, in-game **Lv**, drop weight and flag. Type the in-game level and the stored value is filled in for you.
 
## Command line and source development

On Windows run **python launcher.py EDF5** or **python launcher.py EDF41**. Add --browse to pick a folder again or --no-browser to suppress automatic browser launch. EDFEditor.exe accepts the same arguments.

SGOEDITOR_GAME overrides saved paths and discovery. SGOEDITOR_DATA overrides the per-user data root. SGOEDITOR_MODS, SGOEDITOR_BACKUPS and SGOEDITOR_PORT override individual locations or the port. Clear overrides before switching games.

Run **python -B test_editor.py** to test detection and available stock installations using temporary storage. To build both ZIPs on Windows x64, install PyInstaller 6.22.3 in a Python 3.14 virtual environment and run **python build_release.py** in that environment. Run **python3 build_release.py --source-only** on Linux or macOS to package just the portable source ZIP.

## Vanilla files (Root.cpk)

With **Include vanilla files (Root.cpk)** ticked (under the filter box; remembered between sessions), the list also shows every vanilla SGO that has no copy in `Mods\` yet. Those are greyed and tagged `cpk`.

- They are read directly from the game's `Root.cpk` (CRI CPK; `cpk.py` decrypts its tables and decompresses CRILAYLA). Nothing needs to be extracted first, so this works on any install.
- Opening one shows a blue "Vanilla file" banner. When you save, the edited file is written to the same path under `Mods\` (e.g. `Mods\WEAPON\WEAPON595.SGO`). From then on it is a normal modded file and the ModLoader uses it instead of the archive copy. `Root.cpk` is only ever read, never written.
- To go back to vanilla, delete the file from `Mods\`.
- In the Weapon Table tab, the File column also links to vanilla weapons (`cpk` tag) so you can open them from there.
- If `Mods\` has no `_WEAPONTABLE`/`_WEAPONTEXT`/`CONFIG`, the vanilla ones are used, and saving the table copies them into `Mods\` the same way.
- Extraction was checked against 1361 hand-extracted vanilla weapon files: all byte-identical.

## Editing

- Change a value; edited fields turn amber. **Save** (or Ctrl+S) writes the file.
- Number fields accept decimals for `float` and whole numbers (or `0x..` hex) for `int`. `frames` fields also show seconds at 60 fps.
- Nested lists are collapsible. Short number lists (colours, vectors) are shown inline.
- **Structure editing** (checkbox) adds **dup / del / + add** buttons on list items, and lets you click an `int`/`float` badge to switch the type. Top-level variables can't be added or removed.
- Binary blobs (embedded models/animation data in object files) are shown as "binary blob · N bytes" and are always kept unchanged.
- **Reload** throws away unsaved edits.

### How files are written
- If you only changed numbers, the editor patches those bytes in place, so the rest of the file stays byte-for-byte identical.
- If you changed a string or added or removed list items, the file is rebuilt with the same layout the game's own files use: depth-first node arrays, name table, data blobs, then a sorted and deduplicated UTF-16 string pool. The file keeps its endianness (`\0OGS` big-endian or `SGO\0` little-endian).

**Verification.** All 1060 SGO files under `Mods\` were tested:
- Parse plus in-place save gives identical bytes on all of them.
- A full rebuild gives identical bytes on 966. The other 94 had been written by other tools (including earlier patch scripts). They rebuild to the same data, and sgott exports identical JSON for the original and the rebuilt file.

## Weapon levels (the "×25 thing")

`_WEAPONTABLE` rows are `[id, file, category, drop weight, level, flag]`. The level is a float. The equip menu shows

```
Lv = (int)(level × 0.25 × 100)      → effectively  Lv = trunc(level × 25)
```

This comes from `EDF41.exe` at `0x14047ed1c`: `movss` loads the row's float, then `mulss 0.25`, `mulss 100.0`, `cvttss2si`. It is all single precision, truncated toward zero, and negative results clamp to 0. Consequences:

- Lv N is normally stored as `N / 25`: Lv 1 = 0.04, Lv 23 = 0.92, Lv 50 = 2.0, Lv 100 = 4.0.
- Odd vanilla values still truncate. For example, 0.94 × 25 = 23.5 shows as **Lv 23**, and 0.05 (= 1.25) shows as Lv 1. The **×25=** column shows the exact product.
- When you type a level, the editor stores the smallest float32 that the game displays as that level. If the row already displays as that level, it is left unchanged. 302 vanilla rows give a different Lv with double-precision math, so the editor uses the game's float math exactly.

Other columns:
- **Category**: an index into `SoldierWeaponCategory` in `DEFAULTPACKAGE\CONFIG.SGO`, named via `ETC\TEXTTABLE_STEAM_EN`.
- **Drop wt (?)**: 1.0 for most weapons and 0 for starter gear that never drops. This is an educated guess.
- **Flag**: 1 means starting weapon and 3 means DLC weapon. These meanings come from observed data.
- **Row order matters**: weapons are referenced by row index, and `_WEAPONTEXT` row *i* is the text for table row *i*. So never reorder rows. **dup** appends a copy of a row and its text row at the end, keeping both files the same length.

## Adding or fixing labels

Create labels.json in the per-game settings folder. Include only your overrides. Nested objects merge with the defaults and arrays replace whole arrays. Wrap the example section in braces and remove comments for valid JSON. Reopen the edited SGO to refresh labels.

```json
"weapon": {
  "AmmoDamage": {
    "group": "Damage",                 // section heading
    "label": "Damage",                 // what the editor shows
    "help":  "Damage per bullet …",    // tooltip
    "unit":  "frames",                 // optional: also show seconds (60 fps)
    "items": ["R", "G", "B", "A"]      // optional: names for list elements
  }
}
```

The sections are:

| Section | Files it applies to |
|---|---|
| `weapon` | `Mods\WEAPON\*.SGO` |
| `object` | `Mods\Object\*.SGO` |
| `config` | `CONFIG.SGO` / `PACKAGE.SGO` |
| `*` | every file |

Variables without a label still show up, under "Other (no label yet)". Labels marked `(?)` are best guesses; fix them as you confirm them in game.

## Source files

| File | What it is |
|---|---|
| `launcher.py` | launcher |
| `server.py` | local web server and API (weapon-level math is in `game_level` / `raw_for_level`) |
| `cpk.py` | read-only CPK reader (list/extract files from `Root.cpk`) |
| `sgo.py` | SGO reader/writer, usable from your own scripts: `s = sgo.load(path); s.get('AmmoDamage').v = 50.0; s.save(path)` |
| `index.html` | the UI |
| `labels.json` | field names and tooltips |
| `backups\` | per-game backups created on overwrite |

## License

EDF SGO Editor is available under the [MIT License](LICENSE). Bundled third-party components retain their own licenses. Game files are not included.
