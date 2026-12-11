# encoding: utf-8
"""
UFO Export Tools — Glyphs 4 plugin

Menu File > UFO Export Tools:
- Build Glyphspackage…: window with designspace, output folder (no default:
  choose one) and options by section; the Build button runs the bundled
  ufos_to_glyphspackage.py, then closes the window.
- Export UFOs…: window with the output folder and what happens to every UFO Glyphs
  writes (below); the Export button writes every master of the front font as a UFO,
  named after its designspace source when one matches, then closes the window.
  "Create designspace file" (off by default) writes the designspace from the
  package (axes, sources, instances, variable fonts), overwriting the existing one,
  else in the output folder; for Upright / Italic packages, the other side is kept
  and an ital axis is added.
File > Export > UFO keeps working as usual, with these settings applied.

Runs ufonormalizer on every UFO that Glyphs writes:
File > Export > UFO, font.export(format=UFO), font.save("….ufo"),
and saving a UFO that is open in Glyphs.

Optionally keeps existing files when Glyphs overwrites a UFO
(features.fea, metainfo.plist, fontinfo.plist on by default;
layercontents.plist, kerning.plist, groups.plist, lib.plist off):
they are read before the export and written back afterwards, unchanged.

Writes master custom parameters into lib.plist as top-level lib keys
(see LIB_PARAMETERS; now: master parameter "Slant offset" ->
com.typemytype.robofont.italicSlantOffset),
so each master's UFO gets its own value. Also into a kept lib.plist.

How: Glyphs does not post DOCUMENTEXPORTED for UFO exports (only the
OTF exporter does), so the plugin wraps the UFO writer's methods on
GlyphsFileFormatUFO. Each wrapper calls the original method unchanged
and, once the outermost call has finished, normalizes the UFOs it wrote
and restores the kept files. If anything goes wrong here, the export
itself is never affected; the error is printed to the Macro window log.

Settings: File > UFO Export Tools > Export UFOs… (remembered in Glyphs.defaults).
ufonormalizer (BSD-3, Tal Leming) is bundled in Resources/ufonormalizer.
"""

import objc
import os
import re
import sys
import threading
import time
import traceback

from AppKit import (
	NSBackingStoreBuffered,
	NSButton,
	NSColor,
	NSFont,
	NSMakeRect,
	NSIndexSet,
	NSMenu,
	NSMenuItem,
	NSOffState,
	NSOnState,
	NSPanel,
	NSTextField,
	NSWindowStyleMaskClosable,
	NSWindowStyleMaskTitled,
	NSWindowStyleMaskUtilityWindow,
)
from Foundation import NSURL
from GlyphsApp import Glyphs, FILE_MENU, Message
from GlyphsApp.plugins import GeneralPlugin

# --- settings ---------------------------------------------------------------

PLUGIN_NAME = "UFO Export Tools"
DEFAULTS_PREFIX = "local.glyphsplugin.UFOExportTools."
# earlier identifiers, newest first: their settings are copied over once
OLD_DEFAULTS_PREFIXES = ("com.klim.UFOExportTools.", "com.klim.NormalizeUFOExport.")
NORMALIZE_KEY = DEFAULTS_PREFIX + "enabled"
FLOAT_PRECISION = 10      # ufonormalizer default
WRITE_MOD_TIMES = False   # no org.unifiedfontobject.normalizer.modTimes in lib.plist
CONVERT_NAMES = False     # Glyphspackage to UFO: keep glyph names, no production names
# Export UFOs: "Decompose smart stuff" off. When on, Glyphs' UFO writer also writes the
# inherited (propagated) anchors into every composite .glif (confirmed by Georg
# Seifert). File > Export > UFO uses the
# dialog's own checkbox.
DECOMPOSE_SMART_STUFF = False

# Files that can be kept as they were in the existing UFO: (file name, kept by default).
KEEPABLE_FILES = [
	("features.fea", True),
	("metainfo.plist", True),
	("fontinfo.plist", True),
	("layercontents.plist", False),
	("kerning.plist", False),
	("groups.plist", False),
	("lib.plist", False),
]
KEEP_DEFAULTS = dict(KEEPABLE_FILES)

# Master custom parameters written into lib.plist as top-level lib keys:
# (lib key, master custom parameter name = label in the settings window, on by default).
# To add one: append a line here and to LIB_PARAMETERS in ufos_to_glyphspackage.py,
# which creates the parameters from each UFO's lib.plist.
LIB_PARAMETERS = [
	("com.typemytype.robofont.italicSlantOffset", "Slant offset", True),  # label: "Italic Slant Offset"
]
LIB_DEFAULTS = dict((key, default) for key, _, default in LIB_PARAMETERS)
LIB_PARAMETER_NAMES = dict((key, name) for key, name, _ in LIB_PARAMETERS)


# Background layers: Glyphs writes each master's backgrounds as the UFO layer
# "public.background" (folder glyphs.public.background). Checked: exported as Glyphs
# writes them; unchecked: the layer is left out of the UFO (folder + layercontents.plist
# entry). The glyphspackage keeps its backgrounds either way.
BACKGROUNDS_KEY = DEFAULTS_PREFIX + "ufo.exportBackgrounds"
BACKUPS_KEY = DEFAULTS_PREFIX + "ufo.exportBackupLayers"


def isBackgroundLayer(layerName):
	return layerName == "public.background" or layerName.endswith(".background")


def removeBackgroundLayers(ufos):
	import plistlib
	import shutil
	for ufo in ufos:
		path = os.path.join(ufo, "layercontents.plist")
		if not os.path.isfile(path):
			continue
		with open(path, "rb") as f:
			layers = plistlib.load(f)
		removed = []
		for layerName, folder in layers:
			if not isBackgroundLayer(layerName) or folder == "glyphs":
				continue
			folderPath = os.path.join(ufo, folder)
			if os.path.isdir(folderPath):
				shutil.rmtree(folderPath)
			removed.append(layerName)
		if removed:
			layers = [entry for entry in layers if entry[0] not in removed]
			with open(path, "wb") as f:
				plistlib.dump(layers, f)
			log("backgrounds not exported in %s: %s" % (os.path.basename(ufo), ", ".join(removed)))


def keepKey(fileName):
	return DEFAULTS_PREFIX + "keep." + fileName


def libKey(libKeyName):
	return DEFAULTS_PREFIX + "lib." + libKeyName


# Methods of GlyphsFileFormatUFO that write UFOs. All take (object, NSURL, NSError**).
# Hooked together with a re-entrancy guard, so whichever is the outermost call
# triggers normalization once, with the exact paths the inner calls received.
HOOKED_SELECTORS = [
	"exportFont:toURL:error:",
	"_exportFont:toURL:error:",
	"writeFont:toURL:error:",
	"writeUfo:toURL:error:",
]

# Keep the original IMPs across plugin reloads, so we never wrap a wrapper.
_ORIGINALS_KEY = "_ufo_export_tools_originals"
_state = threading.local()


def log(message):
	print("%s: %s" % (PLUGIN_NAME, message))


def migrateOldSettings():
	"""Copy settings (and window positions) saved under the plugin's earlier
	identifiers. A setting that already exists under the current one is kept."""
	from Foundation import NSUserDefaults
	defaults = NSUserDefaults.standardUserDefaults()
	stored = defaults.dictionaryRepresentation()
	frame = "NSWindow Frame "
	for oldPrefix in OLD_DEFAULTS_PREFIXES:
		for key in list(stored.keys()):
			key = str(key)
			if key.startswith(oldPrefix):
				newKey = DEFAULTS_PREFIX + key[len(oldPrefix):]
			elif key.startswith(frame + oldPrefix):
				newKey = frame + DEFAULTS_PREFIX + key[len(frame + oldPrefix):]
			else:
				continue
			if defaults.objectForKey_(newKey) is None:
				defaults.setObject_forKey_(stored[key], newKey)


def _loadNormalizer():
	resources = os.path.dirname(os.path.abspath(__file__))
	if resources not in sys.path:
		sys.path.insert(0, resources)
	import ufonormalizer
	return ufonormalizer


def setting(key, default=True):
	value = Glyphs.defaults[key]
	return default if value is None else bool(value)


def keepSetting(fileName):
	return setting(keepKey(fileName), KEEP_DEFAULTS[fileName])


def filesToKeep():
	return [name for name, _ in KEEPABLE_FILES if keepSetting(name)]


def libKeysToWrite():
	"""Master-parameter lib keys to write: those checked (or never shown) in the
	Lib parameters list. An unchecked one is dropped by applyLibChoices."""
	choices = libChoices()
	return [key for key, _, _ in LIB_PARAMETERS if keepLibKey(key, choices)]


# --- which UFOs ---------------------------------------------------------------

def _candidateUFOs(path):
	"""A .ufo path as it is; for a folder, the .ufo packages directly inside."""
	if not path:
		return []
	path = os.path.normpath(path)
	if path.lower().endswith(".ufo"):
		return [path]
	if os.path.isdir(path):
		return [
			os.path.join(path, name) for name in sorted(os.listdir(path))
			if name.lower().endswith(".ufo")
		]
	return []


def ufosToNormalize(paths, startTime):
	"""UFOs among the candidates whose metainfo.plist was written since startTime
	(startTime None: the paths are known to be freshly written, no time check)."""
	result = []
	for path in paths:
		for ufo in _candidateUFOs(path):
			if ufo in result or not os.path.isdir(ufo):
				continue
			if not os.path.exists(os.path.join(ufo, "metainfo.plist")):
				continue
			if startTime is not None and os.path.getmtime(os.path.join(ufo, "metainfo.plist")) < startTime - 2:
				continue  # old UFO in the same folder, not part of this export
			result.append(ufo)
	return result


# --- keeping files ------------------------------------------------------------

def snapshotKeptFiles(path, snapshot, fileNames):
	"""Before Glyphs writes: read the files to keep from the existing UFO(s),
	and always lib.plist (the lib.plist keys list restores values from it).
	snapshot: {ufoPath: {fileName: bytes}}. A UFO is only read once per export."""
	fileNames = list(fileNames) + ([] if "lib.plist" in fileNames else ["lib.plist"])
	for ufo in _candidateUFOs(path):
		if ufo in snapshot or not os.path.isdir(ufo):
			continue
		kept = {}
		for name in fileNames:
			filePath = os.path.join(ufo, name)
			if os.path.isfile(filePath):
				with open(filePath, "rb") as f:
					kept[name] = f.read()
		snapshot[ufo] = kept


def restoreKeptFiles(ufos, snapshot):
	"""After Glyphs wrote: put the kept files back (only the files chosen in
	"Keep existing files"; lib.plist is in the snapshot anyway).
	Only for UFOs that were written in this export and existed before."""
	keepNames = filesToKeep()
	for ufo in ufos:
		kept = snapshot.get(ufo)
		if not kept:
			continue  # new UFO, or none of the files existed: keep what Glyphs wrote
		restored = []
		for name, data in kept.items():
			if name not in keepNames:
				continue
			filePath = os.path.join(ufo, name)
			current = None
			if os.path.isfile(filePath):
				with open(filePath, "rb") as f:
					current = f.read()
			if current != data:
				with open(filePath, "wb") as f:
					f.write(data)
				restored.append(name)
		if restored:
			log("kept %s in %s" % (", ".join(restored), os.path.basename(ufo)))


# --- master custom parameters -> lib keys --------------------------------------

GLYPHS_MASTER_ID_KEY = "com.schriftgestaltung.fontMasterID"
GLYPHS_MASTER_PARAMETERS_KEY = "com.schriftgestaltung.fontMaster.customParameters"


def libValue(value):
	"""Custom parameter values typed in Font Info are often strings: "-88" -> -88."""
	if isinstance(value, bool):
		return value
	try:
		number = float(str(value).strip())
	except (TypeError, ValueError):
		return value if isinstance(value, (int, float)) else str(value)
	return int(number) if number == int(number) else number


def _masterParameter(fonts, masterID, name):
	"""Value of the master custom parameter, read from the exported GSFont."""
	for font in fonts:
		try:
			for master in font.masters:
				if master.id == masterID:
					return master.customParameters[name]
		except Exception:
			continue
	return None


def _findMaster(fonts, masterID):
	"""The GSFontMaster with this ID in the exported fonts, or None."""
	if not masterID:
		return None
	for font in fonts:
		try:
			for master in font.masters:
				if master.id == masterID:
					return master
		except Exception:
			continue
	return None


def _libParameter(lib, name):
	"""Fallback: the parameter as Glyphs stored it in lib.plist."""
	for parameter in lib.get(GLYPHS_MASTER_PARAMETERS_KEY) or []:
		try:
			if parameter.get("name") == name:
				return parameter.get("value")
		except AttributeError:
			continue
	return None


def readLibs(ufos):
	"""lib.plist of each UFO as Glyphs just wrote it (before kept files are restored)."""
	import plistlib
	libs = {}
	for ufo in ufos:
		libPath = os.path.join(ufo, "lib.plist")
		if os.path.isfile(libPath):
			with open(libPath, "rb") as f:
				libs[ufo] = plistlib.load(f)
	return libs


def _removeGlyphsParameter(lib, names):
	"""Remove entries with these names from Glyphs' master parameter list in lib.plist
	(and the list itself if it ends up empty). Returns True if something was removed."""
	parameters = lib.get(GLYPHS_MASTER_PARAMETERS_KEY)
	if not isinstance(parameters, list):
		return False
	kept = [p for p in parameters if not (isinstance(p, dict) and p.get("name") in names)]
	if len(kept) == len(parameters):
		return False
	if kept:
		lib[GLYPHS_MASTER_PARAMETERS_KEY] = kept
	else:
		del lib[GLYPHS_MASTER_PARAMETERS_KEY]
	return True


SLANT_OFFSET_KEY = "com.typemytype.robofont.italicSlantOffset"


def computedSlantOffset(ufo):
	"""RoboFont's italic slant offset from the UFO's fontinfo.plist, as in Klim's
	RoboFont script: tan(italicAngle) * xHeight / 2, rounded. None for an upright
	(italic angle 0) or when the values are missing."""
	import math
	import plistlib
	try:
		with open(os.path.join(ufo, "fontinfo.plist"), "rb") as f:
			info = plistlib.load(f)
		angle, xHeight = info.get("italicAngle"), info.get("xHeight")
	except Exception:
		return None
	if not angle or xHeight is None:
		return None
	return int(round(math.tan(angle * math.pi / 180) * (xHeight * 0.5)))


def writeLibParameters(ufos, fonts, keys, glyphsLibs, masterByUFO=None):
	"""Write the master custom parameters named in keys as top-level lib keys.
	The master is found via com.schriftgestaltung.fontMasterID in the lib.plist
	Glyphs wrote (glyphsLibs), so this also works on a kept lib.plist.
	Masters without the parameter: the lib key is left as it is.
	Glyphs' own copy of the parameter ({name: "Slant offset", value: …} in
	com.schriftgestaltung.fontMaster.customParameters) is removed, so the UFO
	only has the RoboFont key (the build reads that key back).
	masterByUFO {ufo path: GSFontMaster}: Export UFOs knows which master it wrote,
	so the value comes straight from that master (no master-ID lookup)."""
	import plistlib
	masterByUFO = masterByUFO or {}
	for ufo in ufos:
		libPath = os.path.join(ufo, "lib.plist")
		if not os.path.isfile(libPath):
			continue
		with open(libPath, "rb") as f:
			lib = plistlib.load(f)
		glyphsLib = glyphsLibs.get(ufo) or lib
		masterID = glyphsLib.get(GLYPHS_MASTER_ID_KEY)
		changed = []
		for key in keys:
			name = LIB_PARAMETER_NAMES.get(key, key)
			value = None
			master = masterByUFO.get(ufo)
			for parameterName in (name, key):  # key: name used by the plugin's first version
				if value is None and master is not None:
					try:
						value = master.customParameters[parameterName]
					except Exception:
						value = None
				if value is None and master is None and masterID:
					value = _masterParameter(fonts, masterID, parameterName)
				if value is None and master is None:
					value = _libParameter(glyphsLib, parameterName)
			if value is None and key == SLANT_OFFSET_KEY and key not in lib:
				# no "Slant offset" parameter and no value yet (UFO first written by
				# Glyphs): calculate it like RoboFont does
				value = computedSlantOffset(ufo)
				if value is not None:
					log("%s: no \"%s\" parameter, %s calculated from italic angle and x-height: %s" % (
						os.path.basename(ufo), name, key, value))
					# also into the package, so the master has it from now on
					target = master if master is not None else _findMaster(fonts, masterID)
					if target is not None:
						try:
							target.customParameters[name] = value
							log("master %s: custom parameter \"%s\" = %s added (save the package)" % (
								target.name, name, value))
						except Exception:
							log("could not add \"%s\" to master %s\n%s" % (name, target.name, traceback.format_exc()))
			if value is None:
				log("! %s: master %shas no \"%s\" parameter, %s left as %s" % (
					os.path.basename(ufo), ("%s " % master.name) if master is not None else "",
					name, key, lib.get(key, "missing")))
			else:
				value = libValue(value)
				if lib.get(key) != value:
					lib[key] = value
					changed.append("%s = %s" % (key, value))
			if _removeGlyphsParameter(lib, (name, key)):
				changed.append("Glyphs parameter \"%s\" removed" % name)
		if changed:
			with open(libPath, "wb") as f:
				plistlib.dump(lib, f)
			log("lib.plist of %s: %s" % (os.path.basename(ufo), ", ".join(changed)))


# --- after export -------------------------------------------------------------

# --- lib.plist keys: keep / drop ----------------------------------------------

# Choices made in the "Lib parameters" list: {key pattern: True (keep) / False (drop)}.
LIB_CHOICES_KEY = DEFAULTS_PREFIX + "ufo.libKeys"
SORT_DESCRIPTOR_KEY = "com.typesupply.defcon.sortDescriptor"
OLD_SORT_DESCRIPTOR_KEY = "com.defcon.sortDescriptor"
_ID_PART = re.compile(r"^[A-Za-z0-9]{10}$")


def libPattern(key):
	"""Row of the list a key belongs to. Keys ending in a random 10-character ID
	(RoboFont guidelines: …guideline.magnetic.kIXaxyGhEO) share one row "….*",
	since each master has its own IDs. Both sortDescriptor keys share one row."""
	if key == OLD_SORT_DESCRIPTOR_KEY:
		return SORT_DESCRIPTOR_KEY
	head, _, last = key.rpartition(".")
	if head and _ID_PART.match(last):
		uppers = sum(1 for c in last if c.isupper())
		digits = sum(1 for c in last if c.isdigit())
		# random IDs (kIXaxyGhEO, pVolm3kALp, GeI5h80hO5), not camelCase words
		# like appVersion / axesValues / glyphOrder (one capital, no digit)
		if uppers >= 3 or (uppers >= 2 and digits >= 1):
			return head + ".*"
	return key


def isGlyphsLibKey(key):
	return key.startswith("com.schriftgestaltung.") or key.startswith("public.")


def defaultLibChoice(pattern):
	"""Checked by default: Glyphs and public keys, master parameters (italic slant
	offset), the sortDescriptor (updated from the glyph order). Others unchecked."""
	return isGlyphsLibKey(pattern) or pattern in LIB_DEFAULTS or pattern == SORT_DESCRIPTOR_KEY


def libChoices():
	stored = Glyphs.defaults[LIB_CHOICES_KEY]
	try:
		return dict(stored) if stored else {}
	except Exception:
		return {}


def keepLibKey(key, choices):
	"""Keys never shown in the list (e.g. only in another master) are kept."""
	pattern = libPattern(key)
	if pattern in choices:
		return bool(choices[pattern])
	return True


def isUpdatedLibKey(key):
	"""Keys Glyphs (or the plugin) writes on every export: com.schriftgestaltung.*,
	public.*, master parameters (Slant offset), the sortDescriptor. For these
	checked means update; for all other keys (RoboFont, other tools, which Glyphs
	doesn't control) checked means keep the previous value. Unchecked always
	means remove."""
	return isGlyphsLibKey(key) or key in LIB_DEFAULTS or key in (SORT_DESCRIPTOR_KEY, OLD_SORT_DESCRIPTOR_KEY)


def _previousValue(lib, old, key, notes):
	"""Put back the value of the previous lib.plist (or remove a key it didn't have)."""
	if key in old:
		if lib.get(key) != old[key]:
			lib[key] = old[key]
			notes.append(key)
	elif key in lib:
		del lib[key]
		notes.append(key)


def applyLibChoices(ufos, snapshot, choices):
	"""Per UFO, after Glyphs wrote lib.plist (old = the UFO's previous lib.plist):
	- unchecked keys are removed;
	- checked Glyphs keys (isUpdatedLibKey): what was just written (updated);
	  sortDescriptor: rewritten from public.glyphOrder (glyph list), old
	  com.defcon.sortDescriptor removed;
	- checked other keys: the previous value as it was (Glyphs writes the reference
	  master's RoboFont keys into every UFO, or none when the designspace was opened
	  unsplit; a key the previous lib.plist didn't have is removed);
	- a new UFO (no previous lib.plist) keeps what Glyphs wrote, minus unchecked keys."""
	import plistlib
	for ufo in ufos:
		libPath = os.path.join(ufo, "lib.plist")
		if not os.path.isfile(libPath):
			continue
		with open(libPath, "rb") as f:
			lib = plistlib.load(f)
		old = None
		data = (snapshot.get(ufo) or {}).get("lib.plist")
		if data:
			try:
				old = plistlib.loads(data)
			except Exception:
				old = None
		dropped, previous = [], []
		for key in sorted(set(lib) | set(old or {})):
			if key in (SORT_DESCRIPTOR_KEY, OLD_SORT_DESCRIPTOR_KEY):
				continue
			if not keepLibKey(key, choices):
				if key in lib:
					del lib[key]
					dropped.append(key)
			elif not isUpdatedLibKey(key) and old is not None:
				_previousValue(lib, old, key, previous)
		# Glyphs' own copy of the master parameters never stays (the build reads the lib key)
		glyphsCopies = [name for key, name, _ in LIB_PARAMETERS if _removeGlyphsParameter(lib, (name, key))]
		sortUpdated = False
		if keepLibKey(SORT_DESCRIPTOR_KEY, choices):
			order = lib.get("public.glyphOrder")
			if order:
				descriptor = [{"type": "glyphList", "ascending": list(order)}]
				if lib.get(SORT_DESCRIPTOR_KEY) != descriptor:
					lib[SORT_DESCRIPTOR_KEY] = descriptor
					sortUpdated = True
			lib.pop(OLD_SORT_DESCRIPTOR_KEY, None)
		else:
			for key in (SORT_DESCRIPTOR_KEY, OLD_SORT_DESCRIPTOR_KEY):
				if lib.pop(key, None) is not None:
					dropped.append(key)
		notes = []
		if dropped:
			notes.append("%d removed" % len(dropped))
		if previous:
			notes.append("%d kept as before" % len(previous))
		if sortUpdated:
			notes.append("sortDescriptor updated from the glyph order")
		if glyphsCopies:
			notes.append("Glyphs' copy of %s removed" % ", ".join('"%s"' % n for n in glyphsCopies))
		with open(libPath, "wb") as f:
			plistlib.dump(lib, f)
		if notes:
			log("lib.plist of %s: %s" % (os.path.basename(ufo), ", ".join(notes)))


LIB_GROUPS = ("RoboFont", "Glyphs", "Other")


def libGroup(pattern):
	"""Section of the Lib parameters list. RoboFont: com.typemytype.* (incl. its
	extensions) and the defcon sortDescriptor (RoboFont's font window sort).
	Glyphs: com.schriftgestaltung.* and public.* (written by Glyphs on export).
	Other: other tools."""
	if pattern.startswith("com.typemytype.") or pattern in (SORT_DESCRIPTOR_KEY, OLD_SORT_DESCRIPTOR_KEY):
		return "RoboFont"
	if isGlyphsLibKey(pattern):
		return "Glyphs"
	return "Other"


def libListItems(rows):
	"""[("header", group) / ("key", pattern, inDefault)]: grouped RoboFont / Glyphs /
	Other, alphabetical within each group; empty groups left out."""
	items = []
	for group in LIB_GROUPS:
		keys = sorted((p, d) for p, d in rows if libGroup(p) == group)
		if keys:
			items.append(("header", group))
			items.extend(("key", p, d) for p, d in keys)
	return items


def libKeyRows(font, folder):
	"""(default master's UFO path, [(row pattern, in default master)]) from the
	existing UFOs of all masters in folder. Default master = Variable Font
	Origin, else the first master. Rows only found in other masters come after."""
	import plistlib
	index = 0
	try:
		origin = font.customParameters["Variable Font Origin"]
		for i, m in enumerate(font.masters):
			if origin in (m.id, m.name):
				index = i
	except Exception:
		pass
	_, names = ufoTargets(font)
	if not folder or not names:
		return None, []
	defaultUFO = os.path.join(folder, names[index]) if index in names else None
	inDefault, inOthers = set(), set()
	for i, name in names.items():
		libPath = os.path.join(folder, name, "lib.plist")
		if not os.path.isfile(libPath):
			continue
		with open(libPath, "rb") as f:
			patterns = set(libPattern(k) for k in plistlib.load(f))
		(inDefault if i == index else inOthers).update(patterns)
	rows = [(p, True) for p in sorted(inDefault)]
	rows += [(p, False) for p in sorted(inOthers - inDefault)]
	return defaultUFO, rows


def afterExport(paths, startTime, snapshot, fonts, masterByUFO=None):
	"""Order: put kept files back, write master parameters into lib.plist
	(also into a kept lib.plist), apply the lib.plist keep/drop choices
	(not on a kept lib.plist), then normalize everything."""
	ufos = ufosToNormalize(paths, startTime)
	if not ufos:
		return
	keys = libKeysToWrite()
	glyphsLibs = {}
	if keys:
		try:
			glyphsLibs = readLibs(ufos)
		except Exception:
			log("FAILED to read lib.plist\n%s" % traceback.format_exc())
	try:
		restoreKeptFiles(ufos, snapshot)
	except Exception:
		log("FAILED to restore kept files\n%s" % traceback.format_exc())
	if not setting(BACKGROUNDS_KEY, True):
		try:
			# backgrounds are removed from the export copy; this only catches an
			# empty background layer Glyphs might still write
			removeBackgroundLayers(ufos)
		except Exception:
			log("FAILED to leave out the background layers\n%s" % traceback.format_exc())
	if keys:
		try:
			writeLibParameters(ufos, fonts, keys, glyphsLibs, masterByUFO)
		except Exception:
			log("FAILED to write master parameters to lib.plist\n%s" % traceback.format_exc())
	if "lib.plist" not in filesToKeep():  # a kept lib.plist stays as it was
		try:
			applyLibChoices(ufos, snapshot, libChoices())
		except Exception:
			log("FAILED to apply the lib.plist choices\n%s" % traceback.format_exc())
	if setting(NORMALIZE_KEY):
		normalizer = _loadNormalizer()
		for ufo in ufos:
			t = time.time()
			try:
				normalizer.normalizeUFO(
					ufo,
					onlyModified=False,
					floatPrecision=FLOAT_PRECISION,
					writeModTimes=WRITE_MOD_TIMES,
				)
				log("normalized %s (%.1f s)" % (os.path.basename(ufo), time.time() - t))
			except Exception:
				log("FAILED to normalize %s\n%s" % (ufo, traceback.format_exc()))


# --- hooking ----------------------------------------------------------------

def _urlPath(url):
	try:
		return url.path() if url is not None else None
	except Exception:
		return None


def _pythonSignature(imp):
	"""Signature for the replacement method: the original's, without
	offsets, with the NSError** marked as an output argument."""
	signature = getattr(imp, "signature", None) or b"c@:@@^@"
	if isinstance(signature, str):
		signature = signature.encode("ascii")
	signature = re.sub(rb"\d+", b"", signature)
	if signature.endswith(b"^@") and not signature.endswith(b"o^@"):
		signature = signature[:-2] + b"o^@"
	return signature


# The UFO export works on a copy of the font (suggested by Georg Seifert), so the
# open font is never changed and nothing has to be reset afterwards:
# - DisableAllAutomaticBehaviour on: otherwise Glyphs exports combining marks
#   with width 0, among other automatic changes. Kept in the real Font Info it
#   would stop Glyphs from decomposing components of non-exporting glyphs in
#   normal OTF/TTF/variable exports, which then fail.
# - Stale public.postscriptNames / public.glyphOrder removed from UFO.lib.
# - "Export backgrounds" off: the layers' backgrounds removed before export.
AUTOMATIC_PARAMETER = "DisableAllAutomaticBehaviour"


# Glyphs names a backup layer (the "+" in the Layers panel, or Duplicate
# layer) with the date and time it was made, e.g. "Dec 11 25, 14:32", in
# the format of the user's locale. A layer the user renamed has no time
# stamp, so it is kept.
_TIME = re.compile(r"\d{1,2}[:.]\d{2}(?:[:.]\d{2})?(?:\s*[AaPp]\.?\s?[Mm]\.?)?")
_DIGITS = re.compile(r"\d+")


def isBackupLayer(layer):
	"""True for a backup layer named with a date and time by Glyphs."""
	try:
		if layer.isMasterLayer or layer.isSpecialLayer or layer.isBraceLayer or layer.isBracketLayer:
			return False
	except Exception:
		return False
	name = layer.name or ""
	if "{" in name or "[" in name:
		return False
	match = _TIME.search(name)
	if not match:
		return False
	rest = name[:match.start()] + " " + name[match.end():]
	return bool(_DIGITS.search(rest))


def exportCopy(font):
	"""A copy of font, prepared for the UFO export (see above)."""
	copy = font.copy()
	copy.customParameters[AUTOMATIC_PARAMETER] = True
	for p in copy.customParameters:
		if p.name == AUTOMATIC_PARAMETER:
			p.active = True
	removed = removeStaleUFOLibKeys(copy)
	if removed:
		log("not exported from Font Info user data UFO.lib (old copy, Glyphs derives them): %s" % ", ".join(removed))
	if not setting(BACKGROUNDS_KEY, True):
		count = 0
		for glyph in copy.glyphs:
			for layer in glyph.layers:
				background = layer.background
				if background is not None and (len(background.shapes) or len(background.anchors)):
					count += 1
				layer.background = None
		log("backgrounds left out (%d layers had one)" % count)
	if not setting(BACKUPS_KEY, False):
		names = []
		for glyph in copy.glyphs:
			backups = [layer for layer in glyph.layers if isBackupLayer(layer)]
			for layer in backups:
				names.append("%s: %s" % (glyph.name, layer.name))
				del glyph.layers[layer.layerId]
		if names:
			log("backup layers left out (%d): %s" % (len(names), ", ".join(names[:20]) + (" ..." if len(names) > 20 else "")))
		else:
			log("backup layers left out (none found)")
	return copy


def _makeWrapper(original):
	def wrapper(self, obj, url, error):
		if getattr(_state, "bypass", False):
			# Glyphspackage to UFO writes to a temporary folder and runs the
			# after-export steps itself, on the final UFO paths
			result = original(self, obj, url, None)
			return result if isinstance(result, tuple) else (result, None)
		depth = getattr(_state, "depth", 0)
		if depth == 0:
			_state.paths = []
			_state.snapshot = {}
			_state.fonts = []
			_state.start = time.time()
		target = obj
		if depth == 0 and obj is not None and hasattr(obj, "masters"):
			try:
				target = exportCopy(obj)  # Glyphs writes the prepared copy
			except Exception:
				log("could not prepare a copy of the font, exporting it as it is\n%s" % traceback.format_exc())
				target = obj
		_state.depth = depth + 1
		path = _urlPath(url)
		_state.paths.append(path)
		for f in (obj, target):  # the real font first: its masters get new parameters
			if f is not None and hasattr(f, "masters") and f not in _state.fonts:
				_state.fonts.append(f)
		try:
			snapshotKeptFiles(path, _state.snapshot, filesToKeep())
		except Exception:
			log("FAILED to read files to keep\n%s" % traceback.format_exc())
		try:
			result = original(self, target, url, None)
		finally:
			_state.depth -= 1
		if not isinstance(result, tuple):
			result = (result, None)
		if _state.depth == 0:
			paths, start, snapshot, fonts = _state.paths, _state.start, _state.snapshot, _state.fonts
			_state.paths, _state.snapshot, _state.fonts = [], {}, []
			if result[0]:
				try:
					afterExport(paths, start, snapshot, fonts)
				except Exception:
					log(traceback.format_exc())
		return result
	return wrapper


def installHooks():
	UFOFormat = objc.lookUpClass("GlyphsFileFormatUFO")
	originals = getattr(sys, _ORIGINALS_KEY, None)
	if originals is None:
		originals = {}
		for name in HOOKED_SELECTORS:
			if UFOFormat.instancesRespondToSelector_(name):
				originals[name] = UFOFormat.instanceMethodForSelector_(name)
		setattr(sys, _ORIGINALS_KEY, originals)
	methods = []
	for name, original in originals.items():
		methods.append(objc.selector(
			_makeWrapper(original),
			selector=name.encode("ascii"),
			signature=_pythonSignature(original),
		))
	objc.classAddMethods(UFOFormat, methods)
	return sorted(originals)


# --- Export All UFOs (front font -> one UFO per master) ------------------------

# Build Glyphspackage options: (key, label, default), shown by section.
# Keys = DEFAULT_OPTIONS in ufos_to_glyphspackage.py.
GP_SECTIONS = [
	("Masters", [
		("alignmentTab", "Open tab with disabled component alignments", True),
		("removeStems", "Remove PostScript stems", True),
	]),
	("Font Info", [
		("writeLastChange", "Write lastChange", False),
	]),
	("UFO parameters", [
		("slantOffset", "Keep Italic Slant Offset", True),
	]),
	("Files", [
		("split", "Split Upright and Italic into two packages", True),
		("glyphData", "Copy GlyphData file next to the packages", False),
		("open", "Open the packages when done", True),
		("leaveDesignspaceOpen", "Leave designspace open when done", False),
	]),
]
DESIGNSPACE_OPTION = ("designspace", "Take values from designspace file", True)
# "Report" section in both windows (off by default): open the Macro window before
# running, so the report is kept (Glyphs 4 only shows output printed while it is open)
REPORT_TITLE = "Show report in Macro window"
GP_REPORT_KEY = DEFAULTS_PREFIX + "gp.showReport"
UFO_REPORT_KEY = DEFAULTS_PREFIX + "ufo.showReport"
GP_OPTIONS = [DESIGNSPACE_OPTION] + [option for _, options in GP_SECTIONS for option in options]


# Build Glyphspackage output folder: relative to the designspace folder ("./",
# "./_no_git/", …; the same for every designspace) or an absolute path when the
# chosen folder is outside the designspace folder.
GP_OUTPUT_KEY = DEFAULTS_PREFIX + "gp.outputFolder"
GP_OUTPUT_DEFAULT = "./"


def outputFolderSetting():
	return Glyphs.defaults[GP_OUTPUT_KEY] or GP_OUTPUT_DEFAULT


def resolveOutputFolder(value, dsPath):
	if os.path.isabs(value):
		return value
	if not dsPath:
		return None
	return os.path.normpath(os.path.join(os.path.dirname(dsPath), value))


def outputFolderValue(path, dsPath):
	"""Chosen folder -> stored value: "./sub/folder/" inside the designspace
	folder, else the absolute path."""
	path = os.path.normpath(path)
	if dsPath:
		base = os.path.normpath(os.path.dirname(dsPath))
		if path == base:
			return "./"
		if path.startswith(base + os.sep):
			return "./" + os.path.relpath(path, base).replace(os.sep, "/") + "/"
	return path


def gpKey(option):
	return DEFAULTS_PREFIX + "gp." + option


def gpOptions():
	options = dict((key, setting(gpKey(key), default)) for key, _, default in GP_OPTIONS)
	options["glyphDataPath"] = glyphDataPath()
	return options


# GlyphData file copied next to the packages when "Copy GlyphData file" is checked
GLYPHDATA_PATH_KEY = DEFAULTS_PREFIX + "gp.glyphDataPath"


# no default path: empty until the user chooses a file
def glyphDataPath():
	return Glyphs.defaults[GLYPHDATA_PATH_KEY] or None


def _resources():
	return os.path.dirname(os.path.abspath(__file__))


def _number(v):
	f = float(v)
	return int(f) if f == int(f) else f


def _isItalicPath(path):
	return "italic" in os.path.basename(path or "").lower()


def findDesignspace(fontPath):
	"""The .designspace next to the font file, or up to three folders up (the
	build's output folder can be a subfolder of the designspace folder)."""
	if not fontPath:
		return None
	candidates = [os.path.dirname(fontPath)]
	for _ in range(3):
		parent = os.path.dirname(candidates[-1])
		if parent == candidates[-1]:
			break
		candidates.append(parent)
	for candidate in candidates:
		try:
			found = sorted(n for n in os.listdir(candidate) if n.lower().endswith(".designspace"))
		except OSError:
			continue
		if found:
			if len(found) > 1:
				log("several designspaces in %s, using %s" % (candidate, found[0]))
			return os.path.join(candidate, found[0])
	return None


def matchMastersToSources(font, ds):
	"""{master index: source UFO path}, by design location. If the font has fewer
	axes than the designspace (Upright / Italic split), the ital axis is left out and
	only sources of the same side ("italic" in the file name) are considered."""
	axes = list(ds.axes)
	sources = list(ds.sources)
	if not any(a.axisTag == "ital" for a in font.axes):
		# a split package (one side only): leave out the ital axis and only use
		# sources of the same side, also when the designspace has no ital axis yet
		# (created from the other side's package)
		axes = [a for a in axes if a.tag != "ital"]
		italic = _isItalicPath(font.filepath)
		sources = [s for s in sources if _isItalicPath(s.path) == italic]
	result = {}
	for index, master in enumerate(font.masters):
		location = [_number(v) for v in list(master.axes)[:len(axes)]]
		for src in sources:
			loc = src.getFullDesignLocation(ds)
			if [_number(loc[a.name]) for a in axes] == location:
				result[index] = src.path
				break
		else:
			log("no designspace source for master %s at %s" % (master.name, location))
	return result


def ufoTargets(font, folder=None):
	"""(default output folder, {master index: UFO file name}) from the designspace,
	if one is found (next to the package, or in folder); masters without a source
	get Glyphs' own file name."""
	dsPath = findDesignspace(font.filepath) or (designspaceIn(folder) if folder else None)
	if not dsPath:
		return (os.path.dirname(font.filepath) if font.filepath else None), {}
	from fontTools.designspaceLib import DesignSpaceDocument
	pairs = matchMastersToSources(font, DesignSpaceDocument.fromfile(dsPath))
	folder = os.path.dirname(os.path.normpath(next(iter(pairs.values())))) if pairs else os.path.dirname(dsPath)
	return folder, dict((i, os.path.basename(p)) for i, p in pairs.items())


# --- Export UFOs: "Create designspace file" (off by default) ------------------
# Writes the designspace after the export, from the package, overwriting the
# existing one (found next to the package, up to three folders up, or in the
# output folder), else <folder>/<Family>.designspace: axes (with mapping from the
# masters' and instances' external / internal values), one source per exported
# master, the named static instances, STAT axis values (axis <labels>, from the
# instance names) and the variable font settings as <variable-fonts>. No style
# map names (stylemapfamilyname / stylemapstylename).
# Split families (Upright / Italic packages): the other side's sources, instances
# and variable fonts are kept from the existing file, and an ital axis
# (0 = Upright, 1 = Italic) is added once both sides are in it.

CREATE_DESIGNSPACE_KEY = DEFAULTS_PREFIX + "ufo.createDesignspace"
ITAL_AXIS = ("ital", "italic")  # tag, designspace axis name


def _externalValues(obj, internal):
	"""External (user) axis values of a master or instance; the internal ones
	when Glyphs has none."""
	try:
		values = [_number(v) for v in list(obj.externalAxesValues)]
		if len(values) == len(internal):
			return values
	except Exception:
		pass
	try:
		locations = obj.customParameters["Axis Location"]
		if locations and len(locations) == len(internal):
			return [_number(loc["Location"]) for loc in locations]
	except Exception:
		pass
	return list(internal)


def _familyName(font):
	return font.familyName or "Untitled"


def _resolveFamily(text, font):
	return (text or "").replace("{{{familyNames}}}", _familyName(font)).strip()


def _instanceFamily(instance, font):
	try:
		name = instance.familyName
	except Exception:
		name = None
	return _resolveFamily(name, font) or _familyName(font)


def _isVariableInstance(instance):
	try:
		return int(instance.type) == 1  # INSTANCETYPEVARIABLE
	except Exception:
		return False


def staticInstances(font):
	"""Named static instances (type INSTANCETYPESINGLE). Variable font settings,
	icons and the Glyphs 4 export-format instances (stored as type "static", no
	name) are left out."""
	result = []
	for instance in font.instances:
		try:
			if int(instance.type) != 0:  # INSTANCETYPESINGLE
				continue
		except Exception:
			pass
		if not (instance.name or "").strip():
			continue
		result.append(instance)
	return result


def variableInstances(font):
	return [i for i in font.instances if _isVariableInstance(i)]


# STAT axis values (designspace axis <labels>). Standard names when the label
# can't come from the instance names (more than one axis besides ital).
STANDARD_LABELS = {
	"wght": {100: "Thin", 200: "ExtraLight", 300: "Light", 400: "Regular", 500: "Medium",
		600: "SemiBold", 700: "Bold", 800: "ExtraBold", 900: "Black", 1000: "ExtraBlack"},
	"wdth": {50: "UltraCondensed", 62.5: "ExtraCondensed", 75: "Condensed", 87.5: "SemiCondensed",
		100: "Normal", 112.5: "SemiExpanded", 125: "Expanded", 150: "ExtraExpanded", 200: "UltraExpanded"},
}
# designspace axis names for registered tags (Klim style: "weight", "italic");
# Glyphs' axis name goes into <labelname xml:lang="en">
REGISTERED_AXIS_NAMES = {"wght": "weight", "wdth": "width", "ital": "italic", "slnt": "slant", "opsz": "optical"}


def _axisName(gsAxis):
	return REGISTERED_AXIS_NAMES.get(gsAxis.axisTag, gsAxis.name)


def _commonLastWord(names):
	"""The last word all names share ("Buch Kursiv", "Fett Kursiv" -> "Kursiv"), or None."""
	words = [n.split()[-1] for n in names if n and n.split()]
	if words and len(set(words)) == 1 and (len(words) > 1 or words[0].lower() == "italic"):
		return words[0]
	return None


def _italicWord(font):
	"""The word naming the italic in this (italic) package's instances: Italic, Kursiv…"""
	return _commonLastWord([i.name.strip() for i in staticInstances(font)]) or "Italic"


def _labelName(styleName, italicWord=None):
	"""Instance name without the italic word: "Buch Kursiv" -> "Buch",
	"Italic" alone -> "" (the default weight's name is elided in the instance name)."""
	words = (styleName or "").split()
	if italicWord and words and words[-1] == italicWord:
		words = words[:-1]
	return " ".join(words)


def axisLabelValues(font, italicWord=None):
	"""{axis index: {user value: label name}} for the STAT table, from the named
	static instances (masters when there are none). An empty name means the
	instance names elide that value (e.g. "Italic" at Regular)."""
	objects = staticInstances(font) or list(font.masters)
	result = dict((i, {}) for i in range(len(font.axes)))
	single = len(font.axes) == 1
	for obj in objects:
		internal = [_number(v) for v in list(obj.axes)]
		external = _externalValues(obj, internal)
		for i, (axis, user) in enumerate(zip(font.axes, external)):
			if single:
				name = _labelName(obj.name.strip(), italicWord)
			else:
				name = STANDARD_LABELS.get(axis.axisTag, {}).get(user)
			if name is not None and result[i].get(user) in (None, ""):
				result[i][user] = name
	return result


def _axisLabels(values, default, AxisLabelDescriptor):
	"""AxisLabelDescriptors sorted by value, from {user value: (name, elidable)}.
	The default value is the Regular of the axis: elidable, and linked to 700 when
	there is one (style linking in STAT). A name left empty by the instance names
	("Italic" at the default weight) becomes "Regular"."""
	labels = []
	for user in sorted(values):
		name, elidable = values[user]
		if not name:
			name = "Regular"
		label = AxisLabelDescriptor(name=name, userValue=user, elidable=bool(elidable) or user == default)
		if user == default and 700 in values and user != 700:
			label.linkedUserValue = 700
		labels.append(label)
	return labels


def _axisPairs(font):
	"""{axis index: {user value: design value}} from masters and static instances."""
	pairs = dict((i, {}) for i in range(len(font.axes)))
	objects = list(font.masters) + staticInstances(font)
	for obj in objects:
		internal = [_number(v) for v in list(obj.axes)]
		external = _externalValues(obj, internal)
		for i, (user, design) in enumerate(zip(external, internal)):
			pairs[i].setdefault(user, design)
	return pairs


def _originMaster(font):
	try:
		originID = font.customParameters["Variable Font Origin"]
	except Exception:
		originID = None
	for master in font.masters:
		if master.id == originID:
			return master
	return font.masters[0]


def _setItal(location, value):
	location[ITAL_AXIS[1]] = value


def designspaceIn(folder):
	"""The .designspace in folder (the first one by name), or None."""
	try:
		found = sorted(n for n in os.listdir(folder) if n.lower().endswith(".designspace"))
	except (OSError, TypeError):
		return None
	return os.path.join(folder, found[0]) if found else None


def designspaceFor(font, folder=None):
	"""The designspace next to the package (or up to three folders up), else the
	one in the UFO output folder."""
	return findDesignspace(font.filepath) or (designspaceIn(folder) if folder else None)


def _isItalicSource(src):
	return _isItalicPath(src.filename or src.path)


def _italLocation(obj, italName):
	for loc in (getattr(obj, "userLocation", None), getattr(obj, "designLocation", None)):
		if loc and italName in loc:
			return loc[italName]
	return None


def _isItalicInstance(inst, italName):
	value = _italLocation(inst, italName) if italName else None
	if value is not None:
		return bool(value)
	return "italic" in (inst.styleMapStyleName or inst.styleName or "").lower()


def _isItalicVF(vf, italName):
	for sub in vf.axisSubsets:
		if italName and sub.name == italName and hasattr(sub, "userValue"):
			return bool(sub.userValue)
	return "italic" in (vf.name or "").lower()


def _renameKeys(location, names):
	if not location:
		return location
	return dict((names.get(k, k), v) for k, v in location.items())


def updateDesignspace(font, folder, masterByUFO, dsPath=None):
	"""Writes the designspace from the package, overwriting the existing one
	(dsPath) or creating <folder>/<Family>.designspace.
	Split packages (no ital axis): the other side's sources, instances and variable
	fonts are kept from the existing file, and an ital axis is added when both
	sides are in it. Returns the designspace path, or None."""
	from fontTools.designspaceLib import (
		AxisDescriptor, DiscreteAxisDescriptor, AxisLabelDescriptor, DesignSpaceDocument,
		InstanceDescriptor, RangeAxisSubsetDescriptor, SourceDescriptor,
		ValueAxisSubsetDescriptor, VariableFontDescriptor)

	ufoByMaster = dict((m.id, path) for path, m in masterByUFO.items())
	if not ufoByMaster:
		return None
	split = not any(a.axisTag == ITAL_AXIS[0] for a in font.axes)
	italic = split and _isItalicPath(font.filepath)
	side = ("Italic" if italic else "Upright") if split else "all masters"

	if not (dsPath and os.path.exists(dsPath)):
		dsPath = os.path.join(folder, _familyName(font).replace(" ", "") + ".designspace")
	old = DesignSpaceDocument.fromfile(dsPath) if os.path.exists(dsPath) else None
	dsFolder = os.path.dirname(dsPath)
	doc = DesignSpaceDocument()
	doc.formatVersion = "5.0"

	# axes from this package
	pairs = _axisPairs(font)
	origin = _originMaster(font)
	originInternal = [_number(v) for v in list(origin.axes)]
	originExternal = _externalValues(origin, originInternal)
	italicWord = _italicWord(font) if italic else None
	labelValues = axisLabelValues(font, italicWord)
	axisNames = []
	for i, gsAxis in enumerate(font.axes):
		users = sorted(pairs[i])
		axis = AxisDescriptor()
		axis.name, axis.tag = _axisName(gsAxis), gsAxis.axisTag
		axis.labelNames = {"en": gsAxis.name}
		axis.minimum, axis.maximum, axis.default = users[0], users[-1], originExternal[i]
		axis.map = [(u, pairs[i][u]) for u in users]
		if all(u == d for u, d in axis.map):
			axis.map = []
		doc.axes.append(axis)
		axisNames.append(axis.name)

	# split packages: keep the other side from the existing designspace
	kept = None
	keptLabels = {}  # axis tag -> {user value: (name, elidable)}
	if split and old is not None:
		oldItal = next((a.name for a in old.axes if a.tag == ITAL_AXIS[0]), None)
		names = {}  # old axis name -> new axis name, by tag
		for a in old.axes:
			if a.tag == ITAL_AXIS[0]:
				names[a.name] = ITAL_AXIS[1]
			else:
				new = next((n for n, g in zip(axisNames, font.axes) if g.axisTag == a.tag), None)
				if new:
					names[a.name] = new
		kept = (
			[s for s in old.sources if _isItalicSource(s) != italic],
			[i for i in old.instances if _isItalicInstance(i, oldItal) != italic],
			[v for v in old.variableFonts if _isItalicVF(v, oldItal) != italic])
		for s in kept[0]:
			s.designLocation = _renameKeys(s.designLocation, names)
		for i in kept[1]:
			i.designLocation = _renameKeys(i.designLocation, names)
			i.userLocation = _renameKeys(i.userLocation, names)
			i.styleMapFamilyName = i.styleMapStyleName = None
		for v in kept[2]:
			for sub in v.axisSubsets:
				sub.name = names.get(sub.name, sub.name)
		if not kept[0]:
			kept = None
		else:
			# the other side's axis values (min / max / map / labels) stay in the axes
			for a in old.axes:
				keptLabels[a.tag] = dict((_number(l.userValue), (l.name, l.elidable)) for l in a.axisLabels)
				axis = next((x for x in doc.axes if x.tag == a.tag), None)
				if axis is None:
					continue
				axis.minimum = min(axis.minimum, a.minimum)
				axis.maximum = max(axis.maximum, a.maximum)
				if a.map:
					known = dict(axis.map) if axis.map else dict((u, u) for u in pairs[axisNames.index(axis.name)])
					for u, d in a.map:
						if u in known and known[u] != d:
							log("! designspace axis %s: %s maps to %s in the %s package, %s in the other side; kept %s" % (
								axis.name, u, known[u], side, d, known[u]))
						known.setdefault(u, d)
					axis.map = sorted(known.items())
			if italicWord is None:  # upright package: the italic word from the kept side
				oldItalLabels = keptLabels.get(ITAL_AXIS[0], {})
				italicWord = oldItalLabels.get(1, (None,))[0] or _commonLastWord([i.styleName for i in kept[1]])

	# STAT labels: this package's values, plus the kept side's for values it doesn't have
	for i, axis in enumerate(doc.axes):
		values = dict((u, (n, None)) for u, n in labelValues[i].items())
		for u, (n, elidable) in keptLabels.get(axis.tag, {}).items():
			if u not in values:
				values[u] = (n, elidable)
			elif not values[u][0]:
				values[u] = (n, True)  # elided in this side's names: kept name, elidable
			elif elidable:
				values[u] = (values[u][0], True)  # elided in the other side's names
		axis.axisLabels = _axisLabels(values, axis.default, AxisLabelDescriptor)

	italValue = None
	if kept:
		ital = DiscreteAxisDescriptor()
		ital.tag, ital.name = ITAL_AXIS
		ital.labelNames = {"en": "Italic"}
		ital.values, ital.default = [0, 1], 0
		ital.axisLabels = [
			AxisLabelDescriptor(name="Upright", userValue=0, elidable=True, linkedUserValue=1),
			AxisLabelDescriptor(name=italicWord or "Italic", userValue=1)]
		doc.axes.append(ital)
		italValue = 1 if italic else 0
		other = 0 if italic else 1
		for s in kept[0]:
			_setItal(s.designLocation, other)
		for i in kept[1]:
			_setItal(i.userLocation if i.userLocation else i.designLocation, other)
		for v in kept[2]:
			if not any(sub.name == ITAL_AXIS[1] for sub in v.axisSubsets):
				v.axisSubsets.append(ValueAxisSubsetDescriptor(name=ITAL_AXIS[1], userValue=other))

	# this package: sources, named static instances, variable fonts
	sources, instances, vfs = [], [], []
	for master in font.masters:
		ufo = ufoByMaster.get(master.id)
		if not ufo:
			continue
		src = SourceDescriptor()
		src.filename = os.path.relpath(ufo, dsFolder)
		src.familyName = _familyName(font)
		src.styleName = master.name
		src.designLocation = dict(zip(axisNames, [_number(v) for v in list(master.axes)]))
		if italValue is not None:
			_setItal(src.designLocation, italValue)
		sources.append(src)
	for instance in staticInstances(font):
		family = _instanceFamily(instance, font)
		inst = InstanceDescriptor()
		inst.familyName = family
		inst.styleName = instance.name.strip()
		inst.filename = "_instances/%s-%s.ufo" % (family.replace(" ", ""), inst.styleName.replace(" ", ""))
		inst.designLocation = dict(zip(axisNames, [_number(v) for v in list(instance.axes)]))
		if italValue is not None:
			_setItal(inst.designLocation, italValue)
		instances.append(inst)
	for instance in variableInstances(font):
		# from the variable font setting: its family name ("{{{familyNames}}} VF") and
		# its name ("Regular" is left out, "Italic", "Roman"…), or its fileName parameter
		family = _instanceFamily(instance, font)
		if family == _familyName(font):
			family += " VF"
		style = (instance.name or "").strip()
		if style == "Regular":
			style = ""
		if italic and not any(w in (family + " " + style).lower() for w in ("italic", (italicWord or "italic").lower())):
			style = (style + " " + (italicWord or "Italic")).strip()  # keep the two sides apart
		vf = VariableFontDescriptor(name=(family + " " + style).strip())
		try:
			fileName = instance.customParameters["fileName"]
		except Exception:
			fileName = None
		if fileName:
			fileName = os.path.basename(str(fileName))
			vf.filename = fileName if fileName.lower().endswith((".ttf", ".otf")) else fileName + ".ttf"
		else:
			vf.filename = family.replace(" ", "") + ("-" + style.replace(" ", "") if style else "") + ".ttf"
		vf.axisSubsets = []
		for n in axisNames:
			axis = doc.getAxis(n)
			vf.axisSubsets.append(RangeAxisSubsetDescriptor(
				name=n, userMinimum=axis.minimum, userMaximum=axis.maximum, userDefault=axis.default))
		if italValue is not None:
			vf.axisSubsets.append(ValueAxisSubsetDescriptor(name=ITAL_AXIS[1], userValue=italValue))
		vfs.append(vf)

	# the default source (Variable Font Origin master, Upright) carries lib, groups,
	# features and info for the variable font, as in Klim's designspaces
	if not italic:
		for master, src in zip([m for m in font.masters if ufoByMaster.get(m.id)], sources):
			if master.id == origin.id:
				src.copyLib = src.copyGroups = src.copyFeatures = src.copyInfo = True

	# Upright first, then Italic; each by weight (and the other axes)
	def order(item):
		loc = item.getFullDesignLocation(doc)
		return [loc.get(ITAL_AXIS[1], 0)] + [loc.get(a.name, 0) for a in doc.axes if a.tag != ITAL_AXIS[0]]
	allSources = sources + (kept[0] if kept else [])
	allInstances = instances + (kept[1] if kept else [])
	doc.sources = sorted(allSources, key=order)
	doc.instances = sorted(allInstances, key=order)
	doc.variableFonts = sorted(vfs + (kept[2] if kept else []), key=lambda v: _isItalicVF(v, ITAL_AXIS[1]))

	defaultLabel = None
	for axis in doc.axes:
		if axis.tag == ITAL_AXIS[0]:
			continue
		for l in axis.axisLabels:
			if l.userValue == axis.default:
				defaultLabel = defaultLabel or l.name
	doc.elidedFallbackName = defaultLabel or "Regular"

	doc.write(dsPath)
	log("%s designspace %s: %s (%d sources, %d instances, %d variable fonts)%s" % (
		"overwrote" if old is not None else "created", os.path.basename(dsPath), side,
		len(sources), len(instances), len(vfs),
		", other side kept from the previous file" if kept else ""))
	return dsPath


def exportMasterUFO(font, masterIndex, folder, fileName, snapshot, keep):
	"""Exports one master with Glyphs' UFO writer into a temporary folder inside
	the output folder, then replaces <folder>/<fileName> (Glyphs' name if None).
	Kept files are read from the old UFO just before it is replaced."""
	import shutil
	import tempfile
	temp = tempfile.mkdtemp(prefix=".ufo-export-", dir=folder)
	try:
		writer = objc.lookUpClass("GlyphsFileFormatUFO").new()
		writer.setConvertNames_(CONVERT_NAMES)
		writer.setDecomposeSmartStuff_(DECOMPOSE_SMART_STUFF)
		writer.setExportOptions_({"SelectedMasterIndexes": NSIndexSet.indexSetWithIndex_(masterIndex)})
		_state.bypass = True
		try:
			result = writer.exportFont_toURL_error_(font, NSURL.fileURLWithPath_(temp), None)
		finally:
			_state.bypass = False
		if isinstance(result, tuple) and not result[0]:
			error = result[1]
			raise RuntimeError(error.localizedDescription() if error else "UFO export failed")
		written = [n for n in os.listdir(temp) if n.lower().endswith(".ufo")]
		if len(written) != 1:
			raise RuntimeError("expected one UFO in the export folder, found %s" % written)
		destination = os.path.join(folder, fileName or written[0])
		snapshotKeptFiles(destination, snapshot, keep)
		if os.path.exists(destination):
			os.rename(destination, os.path.join(temp, "_old.ufo"))
		os.rename(os.path.join(temp, written[0]), destination)
		return destination
	finally:
		shutil.rmtree(temp, ignore_errors=True)


# Packages built before 2026-10-30 keep the reference UFO's public.postscriptNames /
# public.glyphOrder in font.userData["UFO.lib"]; Glyphs writes that stored copy into
# every exported UFO instead of the production names from GlyphData.
STALE_UFO_LIB_KEYS = ("public.postscriptNames", "public.glyphOrder")


def removeStaleUFOLibKeys(font):
	try:
		ufoLib = font.userData["UFO.lib"]
	except Exception:
		ufoLib = None
	if not ufoLib:
		return []
	lib = dict(ufoLib)
	removed = [k for k in STALE_UFO_LIB_KEYS if k in lib]
	if removed:
		for k in removed:
			del lib[k]
		font.userData["UFO.lib"] = lib
	return removed


# Export UFOs: also export the other side's package (Upright / Italic of the same
# designspace) when it is open too.
BOTH_SIDES_KEY = DEFAULTS_PREFIX + "ufo.bothSides"


def otherSidePackage(font):
	"""The open package of the other side (Upright <-> Italic, by "italic" in the
	file name) that belongs to the same designspace, or None."""
	if font is None or not font.filepath:
		return None
	dsPath = findDesignspace(font.filepath)
	italic = _isItalicPath(font.filepath)
	for other in Glyphs.fonts:
		path = other.filepath
		if other is font or not path or path == font.filepath:
			continue
		if not path.lower().endswith((".glyphspackage", ".glyphs")):
			continue
		if _isItalicPath(path) == italic:
			continue
		if dsPath and findDesignspace(path) == dsPath:
			return other
		if not dsPath and not findDesignspace(path) and other.familyName == font.familyName:
			return other  # no designspace yet: same family name
	return None


def exportAllUFOs(font, folder):
	"""Every master of the font as a UFO in folder, with the Export UFOs settings applied."""
	if not os.path.isdir(folder):
		os.makedirs(folder)
	_, names = ufoTargets(font, folder)
	dsPath = designspaceFor(font, folder)
	log("Export All UFOs: %s -> %s" % (os.path.basename(font.filepath or "Untitled"), folder))
	snapshot, keep = {}, filesToKeep()
	done, failed = [], []
	masterByUFO = {}  # final UFO path -> the (real) master it was written from
	copy = exportCopy(font)
	for index, master in enumerate(font.masters):
		try:
			ufo = exportMasterUFO(copy, index, folder, names.get(index), snapshot, keep)
			done.append(ufo)
			masterByUFO[os.path.normpath(ufo)] = master
			log("exported %s -> %s" % (master.name, os.path.basename(ufo)))
		except Exception:
			failed.append(master.name)
			log("FAILED to export %s\n%s" % (master.name, traceback.format_exc()))
	if done:
		afterExport(done, None, snapshot, [font], masterByUFO)
		if setting(CREATE_DESIGNSPACE_KEY, False):
			try:
				updateDesignspace(font, folder, masterByUFO, dsPath)
			except Exception:
				log("could not write the designspace\n%s" % traceback.format_exc())
	summary = "%d UFO%s exported" % (len(done), "" if len(done) == 1 else "s")
	if failed:
		Message(title="Export UFOs", message="%s; failed: %s. Details in the Macro window log." % (summary, ", ".join(failed)))
	else:
		Glyphs.showNotification(PLUGIN_NAME, summary)
	return not failed


def buildGlyphspackages(dsPath, outFolder):
	"""Runs the bundled ufos_to_glyphspackage.py (fresh copy each time)."""
	import importlib
	if _resources() not in sys.path:
		sys.path.insert(0, _resources())
	import ufos_to_glyphspackage
	module = importlib.reload(ufos_to_glyphspackage)
	options = gpOptions()
	written = module.main(dsPath, outFolder, options)
	if written:
		summary = "%d glyphspackage%s built" % (len(written), "" if len(written) == 1 else "s")
		log(summary)
		Glyphs.showNotification(PLUGIN_NAME, summary)
		if not options.get("leaveDesignspaceOpen"):
			closeDocument(dsPath)
	return written


def closeDocument(path):
	"""Closes the open document(s) of this file without asking (a designspace
	can't be saved from Glyphs, so unsaved changes are discarded)."""
	from AppKit import NSDocumentController
	target = os.path.realpath(path)
	closed = 0
	for doc in list(NSDocumentController.sharedDocumentController().documents()):
		url = doc.fileURL()
		if url is None or os.path.realpath(url.path()) != target:
			continue
		try:
			doc.close()  # NSDocument.close: no save prompt
			closed += 1
		except Exception:
			log("could not close %s\n%s" % (os.path.basename(path), traceback.format_exc()))
	log("closed %s" % os.path.basename(path) if closed else "%s was not open" % os.path.basename(path))


def choosePath(title, start, folder=True, fileTypes=None):
	from AppKit import NSOpenPanel
	panel = NSOpenPanel.openPanel()
	panel.setTitle_(title)
	panel.setCanChooseDirectories_(folder)
	panel.setCanChooseFiles_(not folder)
	panel.setCanCreateDirectories_(folder)
	panel.setAllowsMultipleSelection_(False)
	if fileTypes:
		panel.setAllowedFileTypes_(fileTypes)
	if start:
		startFolder = start if os.path.isdir(start) else os.path.dirname(start)
		if os.path.isdir(startFolder):
			panel.setDirectoryURL_(NSURL.fileURLWithPath_(startFolder))
	if panel.runModal() == 1:  # NSModalResponseOK
		return panel.URL().path()
	return None


# --- plugin -----------------------------------------------------------------

class UFOExportTools(GeneralPlugin):

	@objc.python_method
	def settings(self):
		self.name = PLUGIN_NAME

	@objc.python_method
	def start(self):
		try:
			migrateOldSettings()
		except Exception:
			log("could not carry over old settings\n%s" % traceback.format_exc())
		try:
			hooked = installHooks()
			if not hooked:
				log("GlyphsFileFormatUFO has none of the expected methods; nothing hooked.")
		except Exception:
			log("could not hook the UFO exporter\n%s" % traceback.format_exc())

		self.ufoPanel = None
		self.gpPanel = None
		self.fields = {}
		self.ufoFolders = {}   # font file path -> chosen UFO output folder
		self.dsPath = Glyphs.defaults[DEFAULTS_PREFIX + "gp.designspace"]

		# File > UFO Export Tools > …
		submenu = NSMenu.alloc().initWithTitle_(PLUGIN_NAME)
		for title, action in (
			("Build Glyphspackage…", "showGlyphspackageSettings:"),
			("Export UFOs…", "showUFOSettings:"),
		):
			item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, action, "")
			item.setTarget_(self)
			submenu.addItem_(item)
		menuItem = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(PLUGIN_NAME, None, "")
		menuItem.setSubmenu_(submenu)
		Glyphs.menu[FILE_MENU].append(menuItem)

	# --- generic panel ---

	@objc.python_method
	def buildPanel(self, title, rows, autosave):
		"""Floating utility panel built from rows (top to bottom):
		("check", title, defaults key, default, indent) — saved on click
		("section", text) — bold heading with space above
		("label", text) / ("note", text) / ("gap",)
		("path", title, field name, choose action) — path line with a Choose… button
		("button", title, action) — right-aligned, Return key"""
		margin, rowHeight, width = 20, 22, 400
		heights = {"check": rowHeight, "section": 34, "label": rowHeight, "gap": 10, "note": 32, "path": 46, "button": 44, "action": 32}
		if rows and rows[0][0] == "section":
			rows = [("first-section",) + tuple(rows[0][1:])] + list(rows[1:])
		heights["first-section"] = rowHeight
		height = 2 * margin + sum(heights[row[0]] for row in rows)
		panel = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
			NSMakeRect(0, 0, width, height),
			NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskUtilityWindow,
			NSBackingStoreBuffered, True)
		panel.setTitle_(title)
		panel.setReleasedWhenClosed_(False)
		panel.setHidesOnDeactivate_(True)
		if not panel.setFrameUsingName_(autosave):
			panel.center()
		panel.setFrameAutosaveName_(autosave)
		content = panel.contentView()
		inner = width - 2 * margin

		y = height - margin
		for row in rows:
			kind = row[0]
			y -= heights[kind]
			if kind == "check":
				_, text, key, default, indent = row
				box = NSButton.checkboxWithTitle_target_action_(text, self, "toggleSetting:")
				box.setFrame_(NSMakeRect(margin + indent, y, inner - indent, rowHeight))
				box.setIdentifier_(key)
				box.setState_(NSOnState if setting(key, default) else NSOffState)
				box.setToolTip_(text)
				content.addSubview_(box)
			elif kind in ("section", "first-section"):
				text = NSTextField.labelWithString_(row[1])
				text.setFont_(NSFont.boldSystemFontOfSize_(NSFont.systemFontSize()))
				text.setFrame_(NSMakeRect(margin, y + 2, inner, 18))
				content.addSubview_(text)
			elif kind in ("label", "note"):
				text = NSTextField.wrappingLabelWithString_(row[1])
				text.setFrame_(NSMakeRect(margin, y, inner, heights[kind]))
				if kind == "note":
					text.setFont_(NSFont.systemFontOfSize_(NSFont.smallSystemFontSize()))
					text.setTextColor_(NSColor.secondaryLabelColor())
				content.addSubview_(text)
			elif kind == "path":
				_, text, fieldName, action = row
				label = NSTextField.labelWithString_(text)
				label.setFrame_(NSMakeRect(margin + 16, y + 24, inner - 16, 18))
				content.addSubview_(label)
				field = NSTextField.labelWithString_("")
				field.setFrame_(NSMakeRect(margin + 16, y + 2, inner - 16 - 90, 18))
				field.setLineBreakMode_(5)  # NSLineBreakByTruncatingMiddle
				field.setSelectable_(True)
				field.setFont_(NSFont.systemFontOfSize_(NSFont.smallSystemFontSize()))
				content.addSubview_(field)
				self.fields[fieldName] = field
				button = NSButton.buttonWithTitle_target_action_("Choose…", self, action)
				button.setFrame_(NSMakeRect(width - margin - 84, y - 2, 84, 26))
				content.addSubview_(button)
			elif kind == "action":
				_, text, action = row
				button = NSButton.buttonWithTitle_target_action_(text, self, action)
				button.setFrame_(NSMakeRect(margin + 10, y + 2, 230, 28))
				content.addSubview_(button)
			elif kind == "button":
				_, text, action = row
				button = NSButton.buttonWithTitle_target_action_(text, self, action)
				button.setFrame_(NSMakeRect(width - margin - 190, y, 190, 30))
				button.setKeyEquivalent_("\r")
				content.addSubview_(button)
		return panel

	@objc.python_method
	def setField(self, name, path, placeholder="(none)"):
		field = self.fields.get(name)
		if field is not None:
			field.setStringValue_(path or placeholder)
			field.setToolTip_(path or "")

	def toggleSetting_(self, sender):
		key = sender.identifier()
		value = sender.state() == NSOnState
		Glyphs.defaults[key] = value
		log("%s: %s" % (sender.title(), "on" if value else "off"))

	# --- Export UFOs window ---

	def showUFOSettings_(self, sender):
		if self.ufoPanel is None:
			rows = [
				("section", "Folder"),
				("path", "Output folder:", "ufoFolder", "chooseUFOFolder:"),
				("section", "Packages"),
				("check", "Export Upright and Italic packages together", BOTH_SIDES_KEY, False, 16),
				("section", "Designspace"),
				("check", "Create designspace file", CREATE_DESIGNSPACE_KEY, False, 16),
				("section", "Normalize"),
				("check", "Normalize UFOs with ufonormalizer", NORMALIZE_KEY, True, 16),
				("section", "Layers"),
				("check", "Export backgrounds", BACKGROUNDS_KEY, True, 16),
				("check", "Export backup layers", BACKUPS_KEY, False, 16),
				("section", "Keep existing files"),
			]
			for name, default in KEEPABLE_FILES:
				rows.append(("check", name, keepKey(name), default, 16))
			rows.append(("section", "UFO parameters"))
			rows.append(("action", "Show Lib parameters…", "showLibKeys:"))
			rows.append(("section", "Report"))
			rows.append(("check", REPORT_TITLE, UFO_REPORT_KEY, False, 16))
			rows.append(("gap",))
			rows.append(("note", "Also applied to File > Export > UFO and scripts.\nNew UFOs get the files Glyphs writes."))
			rows.append(("button", "Export UFOs", "exportAllUFOs:"))
			self.ufoPanel = self.buildPanel("Export UFOs", rows, DEFAULTS_PREFIX + "ufoPanel")
		self.refreshUFOFolder()
		self.ufoPanel.makeKeyAndOrderFront_(None)

	@objc.python_method
	def ufoFolder(self, font):
		if font is None:
			return None
		chosen = self.ufoFolders.get(font.filepath)
		if chosen:
			return chosen
		try:
			return ufoTargets(font)[0]
		except Exception:
			log(traceback.format_exc())
			return os.path.dirname(font.filepath) if font.filepath else None

	@objc.python_method
	def refreshUFOFolder(self):
		self.setField("ufoFolder", self.ufoFolder(Glyphs.font), "(no font open)")

	def chooseUFOFolder_(self, sender):
		font = Glyphs.font
		if font is None:
			return
		path = choosePath("Output folder for the UFOs", self.ufoFolder(font))
		if path:
			self.ufoFolders[font.filepath] = path
		self.refreshUFOFolder()

	def exportAllUFOs_(self, sender):
		font = Glyphs.font
		self.refreshUFOFolder()
		folder = self.ufoFolder(font)
		if font is None or not folder:
			Message(title="Export UFOs", message="Open a font and choose an output folder first.")
			return
		jobs = [(font, folder)]
		if setting(BOTH_SIDES_KEY, False):
			other = otherSidePackage(font)
			if other is not None:
				# a folder chosen for the front font is used for both
				otherFolder = folder if font.filepath in self.ufoFolders else self.ufoFolder(other)
				jobs.append((other, otherFolder))
		if setting(UFO_REPORT_KEY, False):
			Glyphs.showMacroWindow()
			Glyphs.clearLog()
		if len(jobs) == 1 and setting(BOTH_SIDES_KEY, False):
			log("Export Upright and Italic together: the other package is not open, exporting %s only" % os.path.basename(font.filepath or "Untitled"))
		try:
			ok = True
			for f, fFolder in jobs:
				ok = exportAllUFOs(f, fFolder) and ok
			if ok:
				self.ufoPanel.orderOut_(None)
		except Exception:
			log(traceback.format_exc())
			Message(title="Export UFOs failed", message="Details in the Macro window log.")

	# --- Lib parameters list ---

	def showLibKeys_(self, sender):
		font = Glyphs.font
		if font is None:
			Message(title="Lib parameters", message="Open a font first.")
			return
		ufo, rows = libKeyRows(font, self.ufoFolder(font))
		if not rows:
			Message(title="Lib parameters", message="No existing UFOs of this font found in the output folder.")
			return
		choices = libChoices()
		for pattern, _ in rows:  # what you see is what the export does
			if pattern not in choices:
				choices[pattern] = defaultLibChoice(pattern)
		Glyphs.defaults[LIB_CHOICES_KEY] = choices
		if getattr(self, "libPanel", None) is not None:
			self.libPanel.orderOut_(None)
		self.libPanel = self.buildLibPanel(os.path.basename(ufo) if ufo else "No default master UFO", rows, choices)
		self.libPanel.makeKeyAndOrderFront_(None)

	@objc.python_method
	def buildLibPanel(self, ufoName, rows, choices):
		items = libListItems(rows)
		from AppKit import NSScrollView, NSView
		margin, rowHeight, headerHeight, width = 20, 20, 28, 520
		docHeight = sum(headerHeight if item[0] == "header" else rowHeight for item in items) + 8
		listHeight = min(docHeight, 480)
		height = margin + 36 + listHeight + margin
		panel = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
			NSMakeRect(0, 0, width, height),
			NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskUtilityWindow,
			NSBackingStoreBuffered, True)
		panel.setTitle_("Lib parameters")
		panel.setReleasedWhenClosed_(False)
		panel.setHidesOnDeactivate_(True)
		if not panel.setFrameUsingName_(DEFAULTS_PREFIX + "libPanel"):
			panel.center()
		panel.setFrameAutosaveName_(DEFAULTS_PREFIX + "libPanel")
		content = panel.contentView()
		inner = width - 2 * margin

		title = NSTextField.wrappingLabelWithString_("lib.plist keys of %s (default master) and the other masters." % ufoName)
		title.setFrame_(NSMakeRect(margin, height - margin - 32, inner, 32))
		content.addSubview_(title)

		scroll = NSScrollView.alloc().initWithFrame_(NSMakeRect(margin, margin, inner, listHeight))
		scroll.setHasVerticalScroller_(True)
		scroll.setBorderType_(2)  # NSBezelBorder
		doc = NSView.alloc().initWithFrame_(NSMakeRect(0, 0, inner - 20, docHeight))
		smallFont = NSFont.systemFontOfSize_(NSFont.smallSystemFontSize())
		y = docHeight - 4
		for item in items:
			if item[0] == "header":
				y -= headerHeight
				header = NSTextField.labelWithString_(item[1])
				header.setFont_(NSFont.boldSystemFontOfSize_(NSFont.systemFontSize()))
				header.setFrame_(NSMakeRect(6, y + 2, 200, 18))
				doc.addSubview_(header)
				continue
			_, pattern, inDefaultMaster = item
			y -= rowHeight
			label = pattern
			if not inDefaultMaster:
				label += "  (not in default master)"
			box = NSButton.checkboxWithTitle_target_action_(label, self, "toggleLibKey:")
			box.setFont_(smallFont)
			box.setControlSize_(1)  # small
			box.setFrame_(NSMakeRect(18, y, inner - 42, rowHeight))
			box.setIdentifier_(pattern)
			box.setToolTip_(pattern)
			box.setState_(NSOnState if choices.get(pattern, True) else NSOffState)
			doc.addSubview_(box)
		scroll.setDocumentView_(doc)
		doc.scrollPoint_((0, docHeight))
		content.addSubview_(scroll)
		return panel

	def toggleLibKey_(self, sender):
		choices = libChoices()
		choices[sender.identifier()] = sender.state() == NSOnState
		Glyphs.defaults[LIB_CHOICES_KEY] = choices
		log("lib.plist %s: %s" % (sender.identifier(), "keep" if choices[sender.identifier()] else "drop"))

	# --- Build Glyphspackage window ---

	def showGlyphspackageSettings_(self, sender):
		if self.gpPanel is None:
			key, title, default = DESIGNSPACE_OPTION
			rows = [
				("section", "Folders"),
				("path", "Designspace:", "designspace", "chooseDesignspace:"),
				("check", title, gpKey(key), default, 16),
				("path", "Output folder:", "gpFolder", "chooseGlyphspackageFolder:"),
			]
			for section, options in GP_SECTIONS:
				rows.append(("section", section))
				for key, title, default in options:
					rows.append(("check", title, gpKey(key), default, 16))
					if key == "glyphData":
						rows.append(("path", "GlyphData file:", "glyphDataPath", "chooseGlyphData:"))
			rows.append(("section", "Report"))
			rows.append(("check", REPORT_TITLE, GP_REPORT_KEY, False, 16))
			rows.append(("gap",))
			rows.append(("button", "Build Glyphspackage", "buildGlyphspackages:"))
			self.gpPanel = self.buildPanel("Build Glyphspackage", rows, DEFAULTS_PREFIX + "gpPanel")
		front = Glyphs.font
		if front is not None and (front.filepath or "").lower().endswith(".designspace"):
			self.dsPath = front.filepath
		self.refreshGlyphspackageFields()
		self.gpPanel.makeKeyAndOrderFront_(None)

	@objc.python_method
	def glyphspackageFolder(self):
		return resolveOutputFolder(outputFolderSetting(), self.dsPath)

	@objc.python_method
	def refreshGlyphspackageFields(self):
		self.setField("designspace", self.dsPath)
		self.setField("gpFolder", outputFolderSetting())
		field = self.fields.get("gpFolder")
		if field is not None:
			field.setToolTip_(self.glyphspackageFolder() or "")
		self.setField("glyphDataPath", glyphDataPath())

	def chooseDesignspace_(self, sender):
		path = choosePath("Designspace", self.dsPath, folder=False, fileTypes=["designspace"])
		if path:
			self.dsPath = path
			Glyphs.defaults[DEFAULTS_PREFIX + "gp.designspace"] = path
		self.refreshGlyphspackageFields()

	def chooseGlyphData_(self, sender):
		path = choosePath("GlyphData file", glyphDataPath() or self.dsPath, folder=False, fileTypes=["xml"])
		if path:
			Glyphs.defaults[GLYPHDATA_PATH_KEY] = path
			# choosing a file = use it: check "Copy GlyphData file"
			Glyphs.defaults[gpKey("glyphData")] = True
			for view in self.gpPanel.contentView().subviews():
				if view.identifier() == gpKey("glyphData"):
					view.setState_(NSOnState)
		self.refreshGlyphspackageFields()

	def chooseGlyphspackageFolder_(self, sender):
		start = self.glyphspackageFolder()
		if not (start and os.path.isdir(start)):
			start = self.dsPath
		path = choosePath("Output folder for the glyphspackages", start)
		if path:
			Glyphs.defaults[GP_OUTPUT_KEY] = outputFolderValue(path, self.dsPath)
		self.refreshGlyphspackageFields()

	def buildGlyphspackages_(self, sender):
		if not self.dsPath or not os.path.isfile(self.dsPath):
			Message(title="Build Glyphspackage", message="Choose a designspace first.")
			return
		if not self.glyphspackageFolder():
			Message(title="Build Glyphspackage", message="Choose an output folder first.")
			return
		if setting(gpKey("glyphData"), False) and not (glyphDataPath() and os.path.isfile(glyphDataPath())):
			Message(title="Build Glyphspackage", message="Choose a GlyphData file, or uncheck \u201cCopy GlyphData file next to the packages\u201d.")
			return
		if setting(GP_REPORT_KEY, False):
			Glyphs.showMacroWindow()
		try:
			if buildGlyphspackages(self.dsPath, self.glyphspackageFolder()):
				self.gpPanel.orderOut_(None)
		except Exception:
			log(traceback.format_exc())
			Message(title="Build Glyphspackage failed", message="Details in the Macro window log.")

	@objc.python_method
	def __file__(self):
		return __file__
