# UFO Export Tools.glyphsPlugin

This is a plugin for the [Glyphs font editor](https://glyphsapp.com/) by Georg Seifert. It round-trips UFO sources (for example from RoboFont) and Glyphs packages without unnecessary diffs. After installation, it will add the submenu *File > UFO Export Tools* with two items:

* *Build Glyphspackage…* builds Glyphs packages from a designspace and its UFOs.
* *Export UFOs…* exports every master of the front font as a UFO, normalized with [ufonormalizer](https://github.com/unified-font-object/ufoNormalizer).

Glyphs' own *File > Export > UFO* keeps working as usual, with the *Export UFOs* settings applied.

### Installation

1. Download the complete ZIP file and unpack it, or clone the repository.
2. Double click the .glyphsPlugin file. Confirm the dialog that appears in Glyphs.
3. Restart Glyphs.

The plugin depends on the *FontTools* module. Please install it via *Window > Plugin Manager > Modules.*

### Usage Instructions

1. *File > UFO Export Tools > Build Glyphspackage…:* choose the designspace and an output folder, set the options, click *Build Glyphspackage.*
2. Work on the package in Glyphs.
3. *File > UFO Export Tools > Export UFOs…:* choose the output folder (by default the folder of the designspace sources), set the options, click *Export UFOs.* The UFOs are replaced in place, ready to commit.

Every window remembers its settings. Reports appear in the Macro window when *Show report in Macro window* is checked.

### Build Glyphspackage…

Pick a `.designspace` (the front document is used if it is one) and an output folder. The output folder is relative to the designspace folder: `./` (the default) saves the packages next to the designspace. Choose a subfolder, e.g. `./_no_git/`, and it is used for every designspace from then on. A folder outside the designspace folder is kept as a full path.

| Section | Option | Default |
|---|---|---|
| Folders | Take values from designspace file (axes, master values, instances, Variable Font Origin) | on |
| Masters | Open tab with disabled component alignments | on |
| | Remove PostScript stems | on |
| Font Info | Write lastChange | off |
| UFO parameters | Keep Italic Slant Offset | on |
| Files | Split Upright and Italic into two packages | on |
| | Copy GlyphData file next to the packages (+ GlyphData file: Choose…) | off |
| | Open the packages when done | on |
| | Leave designspace open when done | off |
| Report | Show report in Macro window | off |

What the build always does:

- **Component positions are kept.** If Glyphs' automatic alignment would move a component away from its UFO position, alignment is disabled for it and the UFO position restored. The optional tab lists these glyphs.
- **Slant offset:** RoboFont's `com.typemytype.robofont.italicSlantOffset` becomes the master custom parameter **"Slant offset"** (and goes back on export).
- Master icons are set from the weight.
- Master IDs are kept from the UFOs (split build).
- **Style linking** of the instances comes from the designspace `stylemapstylename` / `stylemapfamilyname` (e.g. Light Italic = Italic of Light, Bold Italic = Bold and Italic of Regular). Without them it is derived from the style name.
- Old packages in the output folder are moved to `_backup/` with a timestamp.

**GlyphData:** if your sources already have a GlyphData file next to them, leave "Copy GlyphData file" off. Otherwise choose a GlyphData file; checked copies it next to the packages so Glyphs uses it.

**Split or not:** with split on, you get `<Family>.glyphspackage` and `<Family>-Italic.glyphspackage`; kerning groups stay separate for uprights and italics. With split off, Glyphs opens the designspace itself and keeps the italic axis, but all masters share one set of kerning groups. Use split for families whose italics have their own groups.

### Export UFOs…

Exports every master of the front font into the output folder (default: the folder of the designspace sources). Each UFO is named after its matching designspace source and replaces the old one.

| Section | Option | Default |
|---|---|---|
| Packages | Export Upright and Italic packages together | off |
| Designspace | Create designspace file | off |
| Normalize | Normalize UFOs with ufonormalizer | on |
| Layers | Export backgrounds | on |
| Layers | Export backup layers | off |
| Keep existing files | features.fea, metainfo.plist, fontinfo.plist | on |
| | layercontents.plist, kerning.plist, groups.plist, lib.plist | off |
| UFO parameters | Show Lib parameters… | — |
| Report | Show report in Macro window | off |

**Export Upright and Italic packages together:** when the other package of the same designspace (Upright ↔ Italic, by "Italic" in the file name) is open too, both are exported in one go. Without a designspace yet, the other open package of the same family name is used.

**Create designspace file:** writes the designspace from the package after the export. It **overwrites** the existing designspace (found next to the package, up to three folders up, or in the output folder); without one, it creates `<FamilyName>.designspace` in the output folder. It takes from the package:
- the axes: registered names (`weight`, `width`, `italic`…) with Glyphs' axis name as the English label name, a mapping from the masters' and instances' external (user) to internal (design) values, and the default from the Variable Font Origin master,
- one source per exported master; the default source (Variable Font Origin master, Upright) copies lib, groups, features and info,
- the named static instances, with `filename` (`_instances/Family-Style.ufo`), without style map names; the unnamed export-format instances are left out,
- STAT axis values as axis `<labels>`: one per instance weight, named after the instance without the italic word ("Buch Kursiv" → Buch). The default value is the axis's Regular: elidable, and linked to 700 when there is one. With more than one axis besides `ital`, the standard names are used for wght and wdth. The `ital` axis gets Upright (elidable, linked to 1) and the italic word of the instance names (Italic, Kursiv…). `elidedfallbackname` is the default weight's label,
- the variable font settings, as `<variable-fonts>`, named after the setting's family name and name ("Regular" left out): e.g. `Baskervville VF` / `Baskervville VF Italic`, files `BaskervvilleVF.ttf` / `BaskervvilleVF-Italic.ttf`, or the setting's `fileName` parameter; with the full axis range.

Sources and instances are sorted Upright first, then Italic, each by weight. Anything else in an existing designspace (rules, lib, layer sources…) is not kept. For a family split into an Upright and an Italic package, the other side's sources, instances, variable font and axis labels are kept from the existing file, and an `ital` axis (0 = Upright, 1 = Italic) is added once both sides are in it.

**Export backgrounds:** unchecked leaves the backgrounds out of the UFOs (no `glyphs.public.background` layer): they are removed from the copy of the font that is exported. The glyphspackage keeps its backgrounds.

**Export backup layers:** unchecked leaves out the backup layers Glyphs names with the date and time they were made (e.g. "Dec 11 25, 14:32"): they are removed from the copy of the font that is exported. Master, brace, bracket and colour layers, and backup layers you renamed (no time stamp in the name), are always exported. The Macro panel lists the layers that were left out. The glyphspackage keeps its backup layers.

**Keep existing files:** checked files are written back exactly as they were before the export.

**Lib parameters:** lists the lib.plist keys found in the existing UFOs, grouped RoboFont / Glyphs / Other.

- Unchecked = **removed**.
- Checked Glyphs keys (`com.schriftgestaltung.*`, `public.*`), Slant offset and the RoboFont sortDescriptor = **updated**.
- Checked RoboFont / Other keys = **kept as before** (Glyphs has no control over them).

The sortDescriptor is rebuilt from the glyph order, so the RoboFont font window shows the same order.

**Slant offset:** each UFO gets `com.typemytype.robofont.italicSlantOffset` from its master's **"Slant offset"** parameter. When the master has none and the UFO has no value yet (e.g. UFOs first written by Glyphs), it is calculated like RoboFont does: `round(tan(italicAngle) × xHeight / 2)` from the UFO's fontinfo.plist (Baskervville Italic: −18°, x-height 440 → −71). The calculated value is also added to the master as its "Slant offset" custom parameter (save the package afterwards). Uprights (italic angle 0) get none. An existing value in the UFO is never recalculated.

### Round-Trip-Safe Settings

For UFOs that come back the way they went in:

- **DisableAllAutomaticBehaviour** while writing UFOs. Without it, combining marks are exported with width 0. The plugin exports a copy of the font with it switched on (Export UFOs and *File > Export > UFO*), so your font is never changed and you don't need it in Font Info. Kept in Font Info, it stops Glyphs from decomposing components of non-exporting glyphs, and normal OTF/TTF/variable exports of such fonts fail.
- **"Decompose smart stuff" off.** Otherwise Glyphs writes inherited anchors into every composite. Export UFOs always exports with it off; in *File > Export > UFO,* uncheck it yourself.

### Tips

- **PostScript names come from GlyphData.** After editing the GlyphData file, reopen the package (or restart Glyphs) before exporting.
- The split build keeps each master's ID from its UFO (`com.schriftgestaltung.fontMasterID`), so rebuilding doesn't change the IDs.
- Keep `public.glyphOrder` complete in every source UFO. Otherwise Glyphs writes an extra `com.schriftgestaltung.glyphOrder` list.
- The Scripting window only shows what is printed while it's open, so tick "Show report in Macro window" before running.

### Requirements

The plugin needs Glyphs 4 and the *FontTools* module. It was tested in Glyphs 4.2. [ufonormalizer](https://github.com/unified-font-object/ufoNormalizer) is included, no installation needed.

### License

Copyright 2026 Rosalie Wagner.
Built on the General Plugin template of the [Glyphs SDK](https://github.com/schriftgestalt/GlyphsSDK) by Georg Seifert (@schriftgestalt).
Developed and tested with [Glyphs MCP](https://github.com/thierryc/Glyphs-mcp) by Thierry Charbonnel.
Includes [ufonormalizer](https://github.com/unified-font-object/ufoNormalizer) by Tal Leming and contributors, under the BSD 3-Clause License (see `Resources/ufonormalizer/LICENSE.txt` inside the plugin).

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

http://www.apache.org/licenses/LICENSE-2.0

See the License file included in this repository for further details.
