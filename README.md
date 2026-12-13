<p align="center">
  <img src="merger_icon.png" width="96" alt="Library Merger icon">
</p>

<h1 align="center">Library Merger for Altium Designer</h1>

<p align="center">
  Merge components downloaded from Altium's <b>Manufacturer Part Search</b> into your project's
  <code>.SchLib</code> / <code>.PcbLib</code>, with one footprint per part, clean names,
  and <b>your own schematic symbols</b>. The pin-to-pad links are checked at every step.
</p>

---

## Why

When you download a part from Manufacturer Part Search (or SnapEDA, Ultra Librarian, SamacSys…), you get a
zip with its own little SchLib/PcbLib. Getting it into a project library by hand is slow and error-prone:

- the download often contains **4 footprint variants** (IPC density A/B/C plus the manufacturer pattern);
- the exact part is often unavailable, so you download a **similar one**, and then the name, ratings, comment
  and description are wrong;
- every vendor draws symbols **in its own style**, so a schematic ends up with five different diode symbols;
- swapping a symbol by hand risks **breaking the pin ↔ pad link**, which shows up as a wrong board.

This tool does all of that in one click, and refuses to write anything it cannot verify.

## Features

### Getting parts
- **Find part (MPN):** type a part number and press Enter. The search opens in your browser at the first
  provider (SamacSys › Ultra Librarian › SnapEDA; the order is the `providers` list in
  `settings.json`). **Next provider ›** opens the next one.
- **Auto-import:** while the window is open, every new zip in your Downloads folder is checked. If it has an
  Altium symbol **and** footprint (`.SchLib` + `.PcbLib`), it is moved into the starting folder and scanned.
  If something is missing, it stays in Downloads and the log names the next provider to try. Other zips are
  never touched. Nothing is downloaded by the tool itself: you download in the browser, where you are logged in.

### Merging
- **Scan** a folder of downloaded zips (or loose `.SchLib`/`.PcbLib` pairs), read in memory without
  extracting.
- **One footprint per part:** choose beforehand which to keep (manufacturer pattern or IPC-7351
  A/B/C). It can be changed per part.
- **Duplicates are skipped**: by name, by manufacturer part number and by Nexar id.
- 3D models, embedded fonts, mechanical layer names and the component parameter table are carried over.
- A footprint without a 3D body gets the separate STEP file that came with its download (SamacSys, Ultra
  Librarian) embedded as its 3D model: on your board's 3D Body layer, at the footprint origin, with the
  model's outline and height. **Fix layers...** does the same for footprints already in the library, when
  their download is still in the starting folder.

### Deleting a part
- **🗑 Delete part...** removes the selected part from the starting folder, from the destination library, or
  both. You tick which and see exactly what goes before confirming.
- In the starting folder, a zip that only held this part goes to the **Recycle Bin**. A zip with other parts
  is rewritten without it, and the old zip goes to the Recycle Bin.
- In the destination library, the symbol is removed, plus its footprint and 3D models if **no other part
  uses them**. The libraries are backed up first, like for a merge.

### Mechanical layers follow your board
- Set **Board (layers)** to your `.PcbDoc` (found automatically in the project of the destination folder).
  Its typed mechanical layers are the standard.
- Every merged footprint's mechanical items are moved to the board's layer of the same kind:
  assembly drawing → **Component Outline**, `.Designator` → **Designator**, 3D bodies → 3D Body,
  courtyard → Courtyard, center marks → Component Center. The kind comes from the download's layer kind,
  its layer name, or the usual numbering of untyped downloads (Mech 1 = 3D, 13 = outline, 15 = courtyard).
  For untyped layers the shape decides too: the largest outline around all pads is the courtyard
  (SamacSys draws the body outline on 15 and the courtyard on 16).
  If a footprint has no outline, its body-outline lines become the outline. Anything that can't be
  classified stays where it is and is reported.
- Lines and fills drawn on the 3D-body layer next to a real 3D body are removed, so every 3D body shows
  the same way in 2D: its filled outline.
- As in `ace_shared_library`: outline and courtyard lines are set to **0.1 mm**, and a footprint whose
  courtyard is closer than 0.2 mm to its pads (or cuts into them) is flagged in the log.
- `colors/Library Merger 3D.PCBSysColors` is Altium's default colour profile with the 3D Body layers
  (Mech 1 / 2) in blue instead of the magenta of Component Outline. Load it in *Preferences → PCB Editor →
  Layer Colors*.
- **Fix layers...** does the same for the footprints already in the library (reading each one's layers from
  its download when it is still in the starting folder), and gives the library the board's layer names,
  kinds and pairs. Run it once per library; a backup is taken.

### Editing parts before merging
- Set the **exact manufacturer part number** when the download is only a similar part. The supplier and
  vault links of the substitute are removed so they don't point to the wrong part.
- Change **ratings**: voltage, current, power, resistance, capacitance, tolerance… Values are normalised
  (`33` → `33V`, `4k7` → `4.7kΩ`, `100n` → `100nF`).
- **Ratings written only in the description are picked up** (e.g. `1:1, 0.168:0.168Ohm, 1500Vrms` on a
  transformer, `3A, 150V` on a diode) and pre-filled as added ratings. The package is also taken from the
  description when the part has no package parameter, and the manufacturer has a drop-down of the usual ones.
- **Parameters as in `ace_shared_library`:** `Comment`, `MPN`, `Manufacturer`, `Value`, `Package` and the
  ratings are kept (`Manufacturer Part Number` and other aliases are renamed); supplier links, dimensions,
  temperatures, RoHS and unnamed parameters are removed.
- **Comment and description are rebuilt automatically**: name = MPN, description =
  `MPN, type, package, ratings, manufacturer`.
- **Variants:** turn one download into several parts (e.g. the same Zener in 3 voltages).
- Edits are saved next to the downloads (`_merger_edits.json`) and restored on the next scan.

### Your own symbols
- Point the tool at a library of your preferred symbols (e.g. `GeneralSchLib.SchLib`). Each downloaded
  symbol is replaced by yours: diode, Zener, Schottky, TVS, LED, resistor, capacitor (polarized or not),
  inductor, N/P-MOSFET, op-amp…
- **Pins are mapped by function, never by pin number.** The cathode pad goes to your cathode pin, the gate
  to your gate. Functions come from the pin names (`A/K`, `+/-`, `G/D/S`, `B/C/E`, `IN+/IN-/OUT/V+/V-`).
  If the names don't say, the tool falls back to the pad names, then to the diode drawing (the triangle tip
  is the cathode).
- Multi-pad pins (e.g. a MOSFET's 4 source pads) are stacked correctly.
- **If none of your symbols fits safely, the downloaded symbol is kept**, with the reason shown.

### Safety
- The libraries are **backed up** before every merge.
- Files are written to a temporary copy, **read back and compared**, and only then replace the originals.
  Both libraries are replaced together or not at all.
- After writing, every new part goes through a **pin ↔ pad check** against its footprint. If one fails, the
  backup is restored automatically.
- **Check library** runs the same check on everything already in a library (read-only).
- Part names that Altium's file format can't store directly (`/`, `:`, more than 31 characters…) are
  handled the way Altium does it (`SectionKeys`).

### Interface
- Two tabs. **Main**: part search, the steps **① Scan → ✎ Edit part → ▦ Fix layers → ② Merge**, the tools,
  the parts table and the log; a line shows where parts come from and go to (click it to change).
  **Settings**: folders, destination libraries, board, symbol library, footprint choice and options.
  The window opens on Settings until both folders are set. Hold the mouse on any control for 3 s to see what it does.
- A colour-coded log with a clear green / red banner when each step finishes.

## Requirements

- Windows with **Altium Designer** (tested with AD23 libraries)
- **Python 3.10+** with tkinter (included in the standard Windows installer)
- [`olefile`](https://pypi.org/project/olefile/)

```bash
pip install olefile
```

## Getting started

1. Clone or download this repository.
2. Start the tool with `Start Library Merger.bat`, or run
   `pythonw LibraryMerger.pyw`.
3. Choose:
   - **Starting folder:** where your downloaded component zips are;
   - **Destination folder:** your project's library folder (pick the SchLib/PcbLib if there are several);
   - optionally **My symbol library:** your preferred symbols. An example library is included and used by
     default (`symbols/GeneralSchLib.SchLib`);
   - **Footprint to keep:** MFG, IPC A, B or C.
4. **① Scan.** Check the table and double-click a part to edit it.
5. **Close the libraries in Altium**, then **② Merge**.
6. In Altium, open the libraries again. If Altium still has the old version open, close it **without
   saving**, because saving would overwrite the merge.

> **Note:** Altium does not reload a library that changed on disk. Always close it before merging and reopen
> it afterwards.

### Starting it from Altium (toolbar button)

Like the SamacSys Library Loader, the tool can sit on an Altium toolbar. A click starts it with the project
you are working on: its own SchLib, PcbLib and board are set automatically (shared libraries outside the
project folder are only used if the project has none). If the window is already open, it comes to the front
and switches to that project.

1. Start the tool once with `Start Library Merger.bat`. It writes `altium\LibraryMerger.PrjScr` and
   `altium\LibraryMerger.pas` with the paths of this folder and of your Python (again whenever they change).
2. Optional test: in Altium, **File » Run Script... » Browse**, pick `altium\LibraryMerger.PrjScr` and run
   `RunLibraryMerger`.
3. In Altium, right-click an empty part of a toolbar » **Customize...** Select any category (e.g. **[All]**;
   **[Custom]** only appears once a custom command exists), click **New...** and fill in:
   - **Process:** `ScriptingSystem:RunScript`
   - **Parameters:** `ProjectName=<this folder>\altium\LibraryMerger.PrjScr|ProcName=LibraryMerger.pas>RunLibraryMerger`
   - **Caption:** `Library Merger`
   - **Image:** `altium\LibraryMerger16.bmp` (`LibraryMerger32.bmp`, `.png` and `.ico` are there too)
4. Drag the new command from the list on the right onto a toolbar. Each editor (schematic, PCB, SchLib,
   PcbLib) has its own toolbars: drag it into each one you want; the command itself is created only once.

### Preparing your symbol library

The repo includes an example library, [`symbols/GeneralSchLib.SchLib`](symbols/GeneralSchLib.SchLib), with 13
common symbols: diode, Zener, Schottky, TVS, resistor, capacitor, polarized capacitor, inductor, N/P-MOSFET,
op-amp, sense resistor and transformer. Use it as is, edit it in Altium, or point the tool at your own library.

Name the pins of your symbols by function so they are recognised automatically:

| Symbol | Pin names |
|---|---|
| Diode, Zener, Schottky, LED, unidirectional TVS | `A`, `K` |
| Polarized capacitor | `+`, `-` (or `P`, `N`) |
| MOSFET | `G`, `D`, `S` |
| BJT | `B`, `C`, `E` |
| Op-amp | `IN+`, `IN-`, `OUT`, `V+`, `V-` |
| Resistor, capacitor, inductor, bidirectional TVS | no names needed (no polarity) |

Pin names can be hidden in the symbol; the tool still reads them. Anything unusual can be set in
**Symbol templates…** and is saved to `<library>.pinroles.json`.

## How it works

Altium `.SchLib` and `.PcbLib` files are OLE compound files. The tool reads them with `olefile` and writes
them with its own compound-file writer. It never goes through Altium, so it works while Altium is closed and
touches nothing else.

| File | Role |
|---|---|
| `LibraryMerger.pyw` | Window (tkinter) |
| `altium_merge_core.py` | Compound-file reader/writer, scan, footprint choice, merge, backup and verification |
| `altium_part_edit.py` | Part number, ratings, comment and description editing |
| `altium_delete.py` | Removing a part from a library pair, a zip or loose files |
| `altium_layers.py` | Board layer standard, layer classification and footprint remapping |
| `altium_step.py` | Embeds a download's separate STEP file as the footprint's 3D model |
| `altium_launch.py` | Start from Altium: project hand-over, one window only, writes the Altium script in `altium/` |
| `altium_fetch.py` | Provider search links, Downloads watcher, zip check and import |
| `altium_symbol_swap.py` | Symbol templates, pin-function mapping and pin ↔ pad checks |
| `symbols/GeneralSchLib.SchLib` | Example symbol library (pins already named by function) |
| `merger_icon.ico/.png` | App icon |

## Limitations

- Multi-part symbols (e.g. a dual op-amp drawn as parts A/B) keep their downloaded symbol.
- Symbols whose pins are only numbered (transformers, 4-terminal sense resistors) need their pin functions
  set once in *Symbol templates…*.
- Footprint names containing `/` or longer than 31 characters are skipped (reported in the log).
- Tested with libraries from Altium Designer 23 and Manufacturer Part Search downloads. Always look over new
  parts in Altium before using them on a board.

## Disclaimer

Not affiliated with or endorsed by Altium. "Altium" and "Altium Designer" are trademarks of their owners.
Use at your own risk and keep your libraries under version control.

## License

[MIT](LICENSE) © 2026 Aris Monaco
