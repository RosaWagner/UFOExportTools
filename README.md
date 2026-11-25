# UFO Export Tools

A Glyphs 4 plugin for round-tripping RoboFont UFO sources and Glyphs packages without unnecessary diffs.

It adds **File > UFO Export Tools** with two items:

- **Build Glyphspackage…** — designspace + UFOs → glyphspackage(s)
- **Export UFOs…** — every master of the front font → UFOs, normalized

Glyphs' own **File > Export > UFO** keeps working and uses the Export UFOs settings.

## Install

1. Quit Glyphs.
2. Copy `UFO Export Tools.glyphsPlugin` into `~/Library/Application Support/Glyphs 4/Plugins/`.
3. Start Glyphs. The menu appears under File.

To update, replace the plugin with the new version and restart Glyphs.

Requires Glyphs 4.0 or later. ufonormalizer is bundled (no install needed).

## Build Glyphspackage…

Pick a `.designspace` (the front document is used if it is one) and an output folder. There is no default path: choose the output folder (and the GlyphData file, if you copy it) before building.

| Section | Option | Default |
|---|---|---|
| Folders | Take values from designspace file (axes, master values, instances, Variable Font Origin) | on |
| Masters | Open tab with disabled component alignments | on |
| | Remove PostScript stems | on |
| Font Info | Write lastChange | off |
| | DisableAllAutomaticBehaviour | on |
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

## Export UFOs…

Exports every master of the front font into the output folder (default: the folder of the designspace sources). Each UFO is named after its matching designspace source and replaces the old one.

| Section | Option | Default |
|---|---|---|
| Packages | Export Upright and Italic packages together | off |
| Normalize | Normalize UFOs with ufonormalizer | on |
| Layers | Export backgrounds | on |
| Keep existing files | features.fea, metainfo.plist, fontinfo.plist | on |
| | layercontents.plist, kerning.plist, groups.plist, lib.plist | off |
| UFO parameters | Show Lib parameters… | — |
| Report | Show report in Macro window | off |

**Export Upright and Italic packages together:** when the other package of the same designspace (Upright ↔ Italic, by "Italic" in the file name) is open too, both are exported in one go.

**Export backgrounds:** unchecked leaves the background layer (`glyphs.public.background`) out of the UFOs and removes it from layercontents.plist. The glyphspackage keeps its backgrounds.

**Keep existing files:** checked files are written back exactly as they were before the export.

**Lib parameters:** lists the lib.plist keys found in the existing UFOs, grouped RoboFont / Glyphs / Other.

- Unchecked = **removed**.
- Checked Glyphs keys (`com.schriftgestaltung.*`, `public.*`), Slant offset and the RoboFont sortDescriptor = **updated**.
- Checked RoboFont / Other keys = **kept as before** (Glyphs has no control over them).

The sortDescriptor is rebuilt from the glyph order, so the RoboFont font window shows the same order.

## Round-trip-safe settings

For UFOs that come back the way they went in:

- **DisableAllAutomaticBehaviour** in Font Info. Without it, combining marks are exported with width 0. Export UFOs warns you when it's missing and can add it.
- **"Decompose smart stuff" off.** Otherwise Glyphs writes inherited anchors into every composite. Export UFOs always exports with it off; in File > Export > UFO, uncheck it yourself.

## Tips

- **PostScript names come from GlyphData.** After editing the GlyphData file, reopen the package (or restart Glyphs) before exporting.
- The split build keeps each master's ID from its UFO (`com.schriftgestaltung.fontMasterID`), so rebuilding doesn't change the IDs.
- Keep `public.glyphOrder` complete in every source UFO. Otherwise Glyphs writes an extra `com.schriftgestaltung.glyphOrder` list.
- The Scripting window only shows what is printed while it's open, so tick "Show report in Macro window" before running.
