# -*- coding: utf-8 -*-
__doc__ = """
UFOs to Glyphspackage — bundled in UFO Export Tools.glyphsPlugin
(File > UFO Export Tools > Build Glyphspackage…).
Also runs as a plain script with the front document = a .designspace and DEFAULT_OPTIONS.

Reads the UFOs listed in a designspace and merges them into Glyphs files:
<Family>.glyphspackage and <Family>-Italic.glyphspackage (or one package if
"split" is off), saved in the output folder (in the plugin: relative to the
designspace folder, "./" by default; as a plain script, a folder dialog asks). The designspace file itself is only read.
"""

import contextlib
import io
import os
import plistlib
import shutil
import time
import uuid

from GlyphsApp import Glyphs, GSFont, GSAxis, GSGlyph, GSInstance, GSControlLayer, Message, GetFolder
from fontTools.designspaceLib import DesignSpaceDocument
from Foundation import NSPoint
import xml.etree.ElementTree as ET

try:
	from GlyphsApp import LTR
except ImportError:
	LTR = 0

ITAL_TAGS = ("ital",)

# lib.plist key -> master custom parameter name.
# The UFO Export Tools plugin writes the parameter back into each UFO's lib.plist on export.
LIB_PARAMETERS = {
	"com.typemytype.robofont.italicSlantOffset": "Slant offset",
}

# Options (the plugin's Glyphspackage Settings window passes its own values)
DEFAULT_OPTIONS = {
	"split": True,               # Upright and Italic in two packages (by "italic" in the UFO file name);
	                             # off: Glyphs opens the designspace itself, one package with the ital axis
	"designspace": True,         # take values from the designspace: axes + mapping (internal and
	                             # external master values), master icons, instances, Variable Font
	                             # Origin. Off: the UFOs' own values only (no instances)
	"removeStems": True,         # remove PostScript stems (font.stems)
	"writeLastChange": False,    # Font Info: unchecked = "Write lastChange" parameter set to off;
	                             # checked = no parameter (Glyphs' default: lastChange is written)
	"disableAutomatic": False,   # Font Info: DisableAllAutomaticBehaviour. Off: UFO Export Tools sets it
	                             # only while writing UFOs (kept in Font Info, it breaks normal exports
	                             # of fonts with non-exporting component glyphs)
	"slantOffset": True,         # lib.plist italicSlantOffset -> master parameter "Slant offset"
	"alignmentTab": True,        # open a tab with the glyphs whose component alignment was disabled
	"glyphData": False,          # copy the GlyphData file ("glyphDataPath") next to the packages
	"glyphDataPath": None,       # chosen in the Build Glyphspackage window
	"open": True,                # open the packages when done
}

# Master icons available in Glyphs 4 (weight only), by upper bound of the user weight
WEIGHT_ICONS = (
	(300, "Light"),
	(399, "SemiLight"),
	(499, "Regular"),
	(649, "SemiBold"),
	(10000, "Bold"),
)


def weight_icon(user_weight):
	for limit, icon in WEIGHT_ICONS:
		if user_weight <= limit:
			return icon
	return "Bold"


def number(v):
	f = float(v)
	return int(f) if f == int(f) else f


def is_italic_file(path):
	return "italic" in os.path.basename(path).lower()


def glyphdata_file(path):
	return path if path and os.path.isfile(path) else None


def ufo_master_id(ufo_path):
	"""com.schriftgestaltung.fontMasterID from the UFO's lib.plist, or None."""
	lib_path = os.path.join(ufo_path, "lib.plist")
	if not os.path.isfile(lib_path):
		return None
	try:
		with open(lib_path, "rb") as f:
			value = plistlib.load(f).get("com.schriftgestaltung.fontMasterID")
	except Exception:
		return None
	return value if isinstance(value, str) and value else None


def ufo_lib_parameters(ufo_path):
	"""(parameter name, value) for the LIB_PARAMETERS keys present in the UFO's lib.plist."""
	lib_path = os.path.join(ufo_path, "lib.plist")
	if not os.path.isfile(lib_path):
		return []
	with open(lib_path, "rb") as f:
		lib = plistlib.load(f)
	return [(name, lib[key]) for key, name in LIB_PARAMETERS.items() if key in lib]


def ufo_component_offsets(ufo_path):
	"""{glyph name: [(base, x, y), ...]} read straight from the UFO's default layer."""
	glyphs_dir = os.path.join(ufo_path, "glyphs")
	with open(os.path.join(glyphs_dir, "contents.plist"), "rb") as f:
		contents = plistlib.load(f)
	result = {}
	for name, filename in contents.items():
		root = ET.parse(os.path.join(glyphs_dir, filename)).getroot()
		comps = [(c.get("base"), float(c.get("xOffset", 0)), float(c.get("yOffset", 0)))
			for c in root.iter("component")]
		if comps:
			result[name] = comps
	return result


def keep_ufo_positions(font, master_id, offsets, tolerance=0.5):
	"""Let Glyphs align the components of every composite in one master. A component
	that moves away from its UFO position gets automatic alignment off and its UFO
	position back, so outlines stay exactly as in the UFO.
	Mixed composites (paths + components) are skipped.
	Returns the names of the glyphs where that happened."""
	fixed = []
	for glyph in font.glyphs:
		layer = glyph.layers[master_id]
		if layer is None:
			continue
		comps = list(layer.components)
		if not comps or layer.paths:
			continue
		# UFO positions: from the .glif when it matches, else as loaded
		ufo_comps = offsets.get(glyph.name)
		if ufo_comps and len(ufo_comps) == len(comps) and all(c.name == u[0] for c, u in zip(comps, ufo_comps)):
			before = [(u[1], u[2]) for u in ufo_comps]
		else:
			before = [(c.position.x, c.position.y) for c in comps]
		try:
			layer.alignComponents()
		except Exception as e:
			print("    ! could not align %s: %s" % (glyph.name, e))
		for c, (x, y) in zip(comps, before):
			if abs(c.position.x - x) > tolerance or abs(c.position.y - y) > tolerance:
				c.automaticAlignment = False
				c.position = NSPoint(x, y)
				if glyph.name not in fixed:
					fixed.append(glyph.name)
	return fixed


def _read_external(obj):
	"""External axis values in axis order. Glyphs 4 returns an ExternalAxesProxy,
	which iterates like a list (it has no keys())."""
	try:
		vals = obj.externalAxesValues
	except Exception:
		return None
	try:
		return [float(v) for v in list(vals)]
	except Exception:
		pass
	try:
		return [float(vals[k]) for k in sorted(vals.keys())]
	except Exception:
		return None


def set_external_axes_values(obj, axes, values):
	"""Set the native external (user) axis values of a master or instance.
	Glyphs 4 writes these to the file itself (as 'Axis Location'), so no
	custom parameter is added here, which would duplicate it."""
	font = obj.font
	axis_ids = [a.axisId for a in font.axes]
	attempts = (
		("externalAxesValues", lambda: setattr(obj, "externalAxesValues", list(values))),
		("setExternalAxesValues_", lambda: obj.setExternalAxesValues_(list(values))),
		("setExternalAxisValueValue_forId_", lambda: [obj.setExternalAxisValueValue_forId_(v, i) for v, i in zip(values, axis_ids)]),
	)
	for label, attempt in attempts:
		try:
			attempt()
		except Exception:
			continue
		if _read_external(obj) == [float(v) for v in values]:
			return label
	print("    ! could not set external axis values %s on %s" % (values, obj.name))
	return None


def remove_stems(font):
	"""Remove the PostScript stem definitions (vStem0, hStem0, ...) and their master values."""
	count = len(font.stems)
	try:
		font.stems = []
	except Exception:
		while len(font.stems):
			del font.stems[0]
	print("  removed %d stem definitions (%d left)" % (count, len(font.stems)))


def instance_is_italic(ds, inst):
	ital = next((a for a in ds.axes if a.tag in ITAL_TAGS), None)
	if ital is not None:
		user = inst.getFullUserLocation(ds)
		return user.get(ital.name, ital.default) != ital.default
	return "italic" in (inst.styleName or "").lower()


def style_linking(family, inst, inst_italic):
	"""(isBold, isItalic, linkStyle) for a designspace instance.
	From stylemapstylename / stylemapfamilyname when present: the link is the
	style-map family minus the family name ("Family Light" -> "Light"),
	or none (= Regular) when the style-map family is the family itself (Italic,
	Bold, Bold Italic). Without style-map names, derived from the style name: Italic ->
	the upright of the same weight, Bold / Bold Italic -> Regular."""
	family = (family or "").strip()
	style = (inst.styleName or "Regular").strip()
	words = style.split()
	upright_words = [w for w in words if w.lower() != "italic"]
	map_style = (inst.styleMapStyleName or "").lower()
	if map_style:
		bold = "bold" in map_style
		italic = "italic" in map_style
	else:
		bold = [w.lower() for w in upright_words] == ["bold"]
		italic = inst_italic or len(upright_words) != len(words)
	if not (bold or italic):
		return False, False, None
	map_family = (inst.styleMapFamilyName or "").strip()
	if map_family and family and map_family.startswith(family):
		link = map_family[len(family):].strip()
	elif bold:
		link = ""
	else:
		link = " ".join(upright_words)
	# linked to Regular: the checkbox is enough, no link style written
	if link.lower() == "regular":
		link = ""
	return bold, italic, link or None


def set_style_linking(gi, bold, italic, link):
	gi.isBold = bold
	gi.isItalic = italic
	if link:
		gi.linkStyle = link
	elif gi.linkStyle:
		gi.linkStyle = ""


def describe_linking(gi):
	if not (gi.isBold or gi.isItalic):
		return ""
	kind = " and ".join(k for k, on in (("Bold", gi.isBold), ("Italic", gi.isItalic)) if on)
	return "  %s of %s" % (kind, gi.linkStyle or "Regular")


def link_imported_instances(ds, font):
	"""Unsplit path: Glyphs created the instances; set their style linking from
	the designspace instance of the same style name."""
	by_name = dict((inst.styleName, inst) for inst in ds.instances if inst.styleName)
	family = font.familyName or ""
	for gi in font.instances:
		inst = by_name.get(gi.name)
		if inst is None:
			print("    instance %-16s not in the designspace, style linking unchanged" % gi.name)
			continue
		set_style_linking(gi, *style_linking(inst.familyName or family, inst, instance_is_italic(ds, inst)))
		print("    instance %-16s%s" % (gi.name, describe_linking(gi) or "  no style linking"))


def add_instances(ds, axes, font, italic):
	"""Replace the font's instances with the designspace instances of this side
	(italic None: all instances)."""
	while len(font.instances):
		del font.instances[0]
	family = font.familyName or ""
	for inst in ds.instances:
		inst_italic = instance_is_italic(ds, inst)
		if italic is not None and inst_italic != italic:
			continue
		user = inst.getFullUserLocation(ds)
		design = inst.getFullDesignLocation(ds)

		gi = GSInstance()
		gi.name = inst.styleName or "Regular"
		font.instances.append(gi)  # must belong to the font before axes can be set
		gi = font.instances[-1]
		gi.axes = [number(design[a.name]) for a in axes]
		set_external_axes_values(gi, axes, [number(user[a.name]) for a in axes])

		set_style_linking(gi, *style_linking(inst.familyName or family, inst, inst_italic))

		for a in axes:
			if a.tag == "wght":
				gi.weightClass = int(round(user[a.name]))
		if inst.familyName and inst.familyName != family:
			gi.familyName = inst.familyName
		if inst.postScriptFontName:
			gi.fontName = inst.postScriptFontName

		print("    instance %-16s %s  weight class %s%s" % (
			gi.name, list(gi.axes), gi.weightClass, describe_linking(gi)))


def merge_side(ds, axes, sources, options, italic):
	"""sources: list of designspace SourceDescriptors for one package
	(one side, upright or italic, or all of them). italic: True / False / None (all)."""

	def design_loc(src):
		loc = src.getFullDesignLocation(ds)
		return [number(loc[a.name]) for a in axes]

	default_loc = [number(a.map_forward(a.default)) for a in axes]
	sources = sorted(sources, key=design_loc)
	ref_src = next((s for s in sources if design_loc(s) == default_loc), sources[0])
	print("  reference master: %s" % os.path.basename(ref_src.path))

	base = GSFont(ref_src.path)
	base.disablesNiceNames = True
	if options["designspace"]:
		ga_list = []
		for a in axes:
			ga = GSAxis()
			ga.name = a.name
			ga.axisTag = a.tag
			ga_list.append(ga)
		base.axes = ga_list

	masters = {}  # source path -> master in base
	masters[ref_src.path] = base.masters[0]

	for src in sources:
		if src is ref_src:
			continue
		print("  adding %s" % os.path.basename(src.path))
		font = GSFont(src.path)
		src_master = font.masters[0]

		new_master = src_master.copy()
		# keep the master ID of the UFO (stable across rebuilds, no lib.plist diff);
		# a new one only if the UFO has none or it is already used in the package
		used = set(m.id for m in base.masters)
		master_id = ufo_master_id(src.path) or src_master.id
		if not master_id or master_id in used:
			master_id = str(uuid.uuid4()).upper()
			print("    new master ID %s" % master_id)
		else:
			print("    master ID %s (from the UFO)" % master_id)
		new_master.id = master_id
		# insert at its place in ascending weight order (sources are sorted;
		# masters lighter than the reference go before it, heavier ones after)
		index = sources.index(src)
		base.masters.insert(index, new_master)
		new_master = base.masters[index]
		for attr in ("ascender", "capHeight", "xHeight", "descender", "italicAngle"):
			try:
				if getattr(new_master, attr) != getattr(src_master, attr):
					setattr(new_master, attr, getattr(src_master, attr))
			except Exception:
				pass
		masters[src.path] = new_master

		# glyph layers
		for src_glyph in font.glyphs:
			target = base.glyphs[src_glyph.name]
			if target is None:
				print("    ! %s not in reference master, added" % src_glyph.name)
				new_glyph = GSGlyph(src_glyph.name)
				new_glyph.unicodes = src_glyph.unicodes
				base.glyphs.append(new_glyph)
				# look it up again (the font may hand back its own object); fall back to ours
				target = base.glyphs[src_glyph.name] or new_glyph
			for layer in src_glyph.layers:
				if layer.associatedMasterId != src_master.id:
					continue
				copy = layer.copy()
				if layer.layerId == src_master.id:
					target.layers[new_master.id] = copy
				else:  # backup / brace / bracket layers
					copy.layerId = str(uuid.uuid4()).upper()
					copy.associatedMasterId = new_master.id
					target.layers.append(copy)

		# kerning of this master
		base.copyKerningFromFont_sourceFontMasterID_targetFontMasterID_direction_(
			font, src_master.id, new_master.id, LTR)

	if options["designspace"]:
		for src in sources:
			m = masters[src.path]
			m.axes = design_loc(src)
			user_loc = [number(a.map_backward(v)) for a, v in zip(axes, design_loc(src))]
			set_external_axes_values(m, axes, user_loc)
	return finish(base, ds, axes, sources, masters, ref_src, options, italic)


def merge_all(ds_path, ds, options):
	"""Not split: Glyphs opens the designspace itself (all masters, all axes incl.
	ital, axis mapping, instances), then the same finishing steps as merge_side."""
	print("  opening the designspace with Glyphs")
	base = GSFont(ds_path)
	base.disablesNiceNames = True
	axes = list(ds.axes)

	# masters <-> sources: by design location, else by style name
	masters = {}
	for src in ds.sources:
		loc = src.getFullDesignLocation(ds)
		target = [number(loc[a.name]) for a in axes]
		m = next((m for m in base.masters if [number(v) for v in list(m.axes)[:len(axes)]] == target), None)
		if m is None and src.styleName:
			m = next((m for m in base.masters if m.name == src.styleName), None)
		if m is None:
			print("    ! no master found for %s" % os.path.basename(src.path))
			continue
		masters[src.path] = m
	sources = [s for s in ds.sources if s.path in masters]
	default_loc = [number(a.map_forward(a.default)) for a in axes]
	ref_src = next((s for s in sources
		if [number(s.getFullDesignLocation(ds)[a.name]) for a in axes] == default_loc), sources[0])
	print("  %d masters, reference master: %s" % (len(sources), os.path.basename(ref_src.path)))
	if not options["designspace"]:
		print("  (values come from the designspace anyway when Glyphs opens it unsplit)")
	return finish(base, ds, axes, sources, masters, ref_src, options, None, glyphs_import=True)


# Keys of the reference UFO's lib that Glyphs keeps in font.userData["UFO.lib"] but
# must derive itself on export: a stored copy is written into every exported UFO as
# is, e.g. old public.postscriptNames instead of the production names from GlyphData.
STALE_UFO_LIB_KEYS = ("public.postscriptNames", "public.glyphOrder")


def remove_stale_ufo_lib_keys(font):
	"""Remove STALE_UFO_LIB_KEYS from font.userData["UFO.lib"]. Returns the removed keys."""
	try:
		ufo_lib = font.userData["UFO.lib"]
	except Exception:
		ufo_lib = None
	if not ufo_lib:
		return []
	lib = dict(ufo_lib)
	removed = [k for k in STALE_UFO_LIB_KEYS if k in lib]
	if removed:
		for k in removed:
			del lib[k]
		font.userData["UFO.lib"] = lib
	return removed


def finish(base, ds, axes, sources, masters, ref_src, options, italic, glyphs_import=False):
	"""Steps after the masters are in place. masters: source path -> GSFontMaster.
	glyphs_import: Glyphs opened the designspace itself, so axes, mapping and
	instances are already there."""
	# master icon from the user weight
	if options["designspace"] or glyphs_import:
		for src in sources:
			m = masters[src.path]
			loc = src.getFullDesignLocation(ds)
			for a in axes:
				if a.tag == "wght":
					v = number(a.map_backward(loc[a.name]))
					m.iconName = weight_icon(v)
					print("    %-20s icon: %s (weight %s)" % (m.name, m.iconName, v))

	# always: components Glyphs would move get alignment off and keep their UFO position
	order = dict((g.name, i) for i, g in enumerate(base.glyphs))
	moved = {}  # master id -> glyph names in font order
	for src in sources:
		m = masters[src.path]
		names = sorted(set(keep_ufo_positions(base, m.id, ufo_component_offsets(src.path))),
			key=lambda n: order.get(n, 0))
		moved[m.id] = names
		print("    %-20s alignment disabled in %d glyphs" % (m.name, len(names)))
		if names:
			print("      " + ", ".join(names[:40]) + (" …" if len(names) > 40 else ""))

	# lib keys (RoboFont italic slant offset, …) -> master custom parameters, per master
	# (Glyphs itself only keeps the reference UFO's lib, in font.userData["UFO.lib"])
	if options["slantOffset"]:
		for src in sources:
			m = masters[src.path]
			for name, value in ufo_lib_parameters(src.path):
				m.customParameters[name] = value
				print("    %-20s %s = %s" % (m.name, name, value))

	if options["designspace"]:
		base.customParameters["Variable Font Origin"] = masters[ref_src.path].id
	if not options["writeLastChange"]:
		base.customParameters["Write lastChange"] = False
	if options["disableAutomatic"]:
		base.customParameters["DisableAllAutomaticBehaviour"] = True
	removed = remove_stale_ufo_lib_keys(base)
	if removed:
		print("  removed from the font's UFO.lib user data (Glyphs derives them on export): %s" % ", ".join(removed))
	if options["removeStems"]:
		remove_stems(base)
	if not options["designspace"]:
		while len(base.instances):
			del base.instances[0]
	elif not glyphs_import:
		add_instances(ds, axes, base, italic=italic)
	else:
		link_imported_instances(ds, base)
	print("    %d instances" % len(base.instances))

	for src in sources:
		m = masters[src.path]
		print("    %-20s kerning: %d pairs" % (m.name, sum(len(v) for v in (base.kerning.get(m.id) or {}).values())))
	return base, moved


def main(ds_path=None, out_folder=None, options=None):
	"""Build the glyphspackage(s). Returns the saved paths.
	The report is collected while building and printed to the Macro window at
	the very end, after the packages are open: in Glyphs 4 the Macro window came
	up empty after a build that opened documents (2026-10-30), so nothing is
	printed before that point."""
	report = io.StringIO()
	try:
		with contextlib.redirect_stdout(report):
			return _build(ds_path, out_folder, options)
	finally:
		Glyphs.clearLog()
		print(report.getvalue().rstrip())


def _build(ds_path=None, out_folder=None, options=None):
	opts = dict(DEFAULT_OPTIONS)
	opts.update(options or {})
	if ds_path is None:
		doc_font = Glyphs.font
		ds_path = doc_font.filepath if doc_font else None
	if not ds_path or not ds_path.lower().endswith(".designspace"):
		Message(title="No designspace", message="Choose a .designspace file (or open one in Glyphs).")
		return []
	if not out_folder:
		out_folder = GetFolder(message="Output folder for the glyphspackages")
	if not out_folder:
		return []

	print("Designspace: %s" % ds_path)
	print("Output folder: %s" % out_folder)
	ds = DesignSpaceDocument.fromfile(ds_path)
	if not os.path.isdir(out_folder):
		os.makedirs(out_folder)

	if opts["split"]:
		axes = [a for a in ds.axes if a.tag not in ITAL_TAGS]
		groups = (
			("Upright", [s for s in ds.sources if not is_italic_file(s.path)], "", False),
			("Italic", [s for s in ds.sources if is_italic_file(s.path)], "-Italic", True),
		)
	else:
		axes = list(ds.axes)
		groups = (("All masters", list(ds.sources), "", None),)  # built by merge_all

	written = []
	for label, sources, suffix, italic in groups:
		if not sources:
			continue
		print("\n== %s ==" % label)
		if opts["split"]:
			font, moved = merge_side(ds, axes, sources, opts, italic)
		else:
			font, moved = merge_all(ds_path, ds, opts)
		name = (font.familyName or "Untitled").replace(" ", "") + suffix + ".glyphspackage"
		path = os.path.join(out_folder, name)
		if os.path.exists(path):
			backup = os.path.join(out_folder, "_backup")
			if not os.path.isdir(backup):
				os.makedirs(backup)
			dest = os.path.join(backup, "%s_%s.glyphspackage" % (name[:-len(".glyphspackage")], time.strftime("%Y%m%d-%H%M%S")))
			shutil.move(path, dest)
			print("  existing file moved to _backup/%s" % os.path.basename(dest))
		font.save(path)
		written.append((path, moved))
		print("  saved %s" % path)

	if opts["glyphData"]:
		gd = glyphdata_file(opts.get("glyphDataPath"))
		if gd:
			# replaces a file of the same name in the output folder (history is in git)
			target = os.path.join(out_folder, os.path.basename(gd))
			if os.path.abspath(gd) != os.path.abspath(target):
				shutil.copy2(gd, target)
				print("\n%s copied from %s" % (os.path.basename(gd), gd))
		else:
			print("\n! GlyphData file not found: %s" % opts.get("glyphDataPath"))
	print("Done.")

	# open the results ("open"); a package with disabled alignments is also opened
	# for its tab ("alignmentTab"): those glyphs in the master where it happened,
	# one line per master
	for path, moved in written:
		showTab = opts["alignmentTab"] and any(moved.values())
		if not (opts["open"] or showTab):
			continue
		Glyphs.open(path)
		opened = Glyphs.font
		if opened is None or not showTab:
			continue
		layers = []
		for master in opened.masters:
			names = moved.get(master.id) or []
			if not names:
				continue
			if layers:
				layers.append(GSControlLayer.newline())
			layers.extend(opened.glyphs[n].layers[master.id] for n in names)
		opened.newTab(layers)
	return [path for path, _ in written]


if __name__ == "__main__":
	main()
