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

### Merging
- **Scan** a folder of downloaded zips (or loose `.SchLib`/`.PcbLib` pairs), read in memory without
  extracting.
- **One footprint per part:** choose beforehand which to keep (manufacturer pattern or IPC-7351
  A/B/C). It can be changed per part.
- **Duplicates are skipped**: by name, by manufacturer part number and by Nexar id.
- 3D models, embedded fonts, mechanical layer names and the component parameter table are carried over.

### Editing parts before merging
- Set the **exact manufacturer part number** when the download is only a similar part. The supplier and
  vault links of the substitute are removed so they don't point to the wrong part.
- Change **ratings**: voltage, current, power, resistance, capacitance, tolerance… Values are normalised
  (`33` → `33V`, `4k7` → `4.7kΩ`, `100n` → `100nF`).
- **Ratings written only in the description are picked up** (e.g. `1:1, 0.168:0.168Ohm, 1500Vrms` on a
  transformer, `3A, 150V` on a diode) and pre-filled as added ratings. The package is also taken from the
  description when the part has no package parameter, and the manufacturer has a drop-down of the usual ones.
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
- Simple window: **① Scan → ✎ Edit part → ② Merge**. Hold the mouse on any control for 3 s to see what it does.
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
