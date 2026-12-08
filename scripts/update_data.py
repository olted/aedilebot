#!/usr/bin/env python3
"""Rebuild AedileBot's data/ files from a Foxhole datamine dump. (thank you blodo)
script written with assistance from claude, reviewed manually by glowdust

Usage (from the repo root):
    python scripts/update_data.py tmp/source                 # update data/ in place
    python scripts/update_data.py tmp/source --dry-run       # only write the report
    python scripts/update_data.py tmp/source --game-version U67 --bot-version 0.8.67

Where every value in data/ comes from
-------------------------------------
Each field the bot reads comes from exactly one of:
  1. the datamine (the source directory), through the derive_* functions below;
  2. data_manual/: the hand-maintained values the datamine doesn't have
     (display keys, aliases, weapon text, names of bot-specific variants), plus
     the links that say which source entry an entity comes from.

Overrides are applied on top of source values. To pin a field the source gets
wrong, add that field to the entity's override.

data_manual/ layout (one overrides file per generated data/ file)
------------------------------------------------------------------
  Targets.json      {"<display key>": {"ObjectType": ..., "Dev Name": <source key>, <manual fields>, <_controls>}}
  Weapons.json      {"<display key>": {"Dev Name": <ammo key>, <link fields>, <manual fields>, <_controls>}}
  Damage.json       {"<damage type>": {"<mitigation column>": "<value>"}}   # cell/row overrides
  Bunker_piece.json {"<mod key>": {"sources": [<T1 key>, <T2 key>, <T3 key>],
                                   "health"|"si"|"repair": [<value or null> x3]}}
  config.json       {"kinetic_multiplier_extra_ammo": ["AircraftAmmo"]}
Control keys start with "_" and are never written to data/:
  targets: "_source" picks the source file (e.g. "structures_shippables"),
           "_emplaced" (bool) makes an emplacement entry the emplaced version.
  weapons: "_source_structure" + "_source_field" give the damage of AI structure
           guns that have no ammo entry. The gun multiplier always comes from a
           link field (Infantry Weapon / Mount / Emplacement / Tripod Dev Name).
Platform weapon entries (with a link field) that hit exactly like the base entry
for their ammo (same Dev Name, no link) are folded into it in data/: their Name
and aliases become aliases of the base entry (see fold_platforms).
Field values in overrides are strings, as in data/.

To add an entity the bot doesn't have yet (the report lists them), add an
override with its ObjectType, Dev Name and aliases; the rest comes from source.
If data_manual/ has no overrides files yet, they are seeded from the current
data/ files first, so no hand-written value is lost.
"""

import argparse
import json
import math
import re
import sys
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path

# Game-wide constant that is not in the datamine: kinetic damage is scaled by 1.25.
KINETIC_DAMAGE_MULTIPLIER = 1.25
KINETIC_DAMAGE_TYPES = {"LightKinetic", "HeavyKinetic", "AntiTankKinetic"}

STRUCTURE_FILES = [
    "structures_bunkers",
    "structures_other",
    "structures_facilities",
    "structures_shippables",
]
TARGET_SOURCE_FILES = {
    "Vehicles": ["vehicles"],
    "Aircraft_Parts": ["aircraft_parts"],
    "Structures": STRUCTURE_FILES,
    "Multitier_structures": ["structures_other"],
    "Emplacements": ["structures_emplacements"],
    "Tripods": ["structures_tripods"],
}
REQUIRED_SOURCE_FILES = sorted(
    {f for files in TARGET_SOURCE_FILES.values() for f in files}
    | {"aircraft", "ammo", "weapons", "mounts", "damagetypes", "damageprofiles"}
)

ARMOUR_TO_MITIGATION = {"NoArmour": "Nomitigation"}  # everything else maps 1:1

# Output field order (fields not listed keep their order after these).
FIELD_ORDER = [
    "Name", "Additional Names", "Dev Name", "Cost", "Health", "Armour Health",
    "Min Base Penetration Chance", "Max Base Penetration Chance", "Mitigation Type",
    "Disable Level", "Repair Cost", "Slots",
    "Main Weapon (damage bonus)(max range, reach)(artillery range)",
    "Reload time (pre-reload+reload) (magazine size) (artillery spread?)",
    "Secondary Weapon", "Tracks Disable Chance", "Engine Disable Chance",
    "Main Gun Disable Chance", "Secondary Gun Disable Chance",
    "Bmat cost", "Cost: Rmat", "Cost: Bmat", "Cost: Concrete", "Cost: Excavation",
    "DecayStartHours", "DecayDurationHours", "RepairCost", "StructuralIntegrity",
    "Damage", "DamageType",
]

# ---------------------------------------------------------------- seeding tables
# Used only when the data_manual/ files are first created. Afterwards the links
# live in data_manual/ and are edited there.

# Fields of today's data that are unused filler or superseded by derived fields.
# They are not carried into overrides for entities that have a source entry.
SEED_DROP_ALWAYS = {"", "Speed", "-"}
_LEGACY_STRUCTURE_FIELDS = {
    "Rmat cost", "Bmat cost", "Concrete cost", "Shovel digs", "Sandbag cost",
    "Barbed wire cost", "Metal beam cost", "StoredItemCapacity",
    "RamDamageReceivedFlags", "bCanBeHarvested", "IsVaultable",
    "bIsDamagedWhileDrivingOver",
}
_PLACEHOLDER_VEHICLE_FIELDS = {
    "Armour Health", "Min Base Penetration Chance", "Max Base Penetration Chance",
    "Disable Level", "Slots", "Secondary Weapon", "Tracks Disable Chance",
    "Engine Disable Chance", "Main Gun Disable Chance", "Secondary Gun Disable Chance",
}
SEED_DROP = {
    "Vehicles": _LEGACY_STRUCTURE_FIELDS
    | {"DecayStartHours", "DecayDurationHours", "RepairCost", "StructuralIntegrity"},
    "Aircraft_Parts": {"Cost", "Armour Health", "Min Base Penetration Chance",
                       "Max Base Penetration Chance"},
    "Structures": _LEGACY_STRUCTURE_FIELDS,
    "Multitier_structures": {"StoredItemCapacity"},
    "Emplacements": _PLACEHOLDER_VEHICLE_FIELDS,
    "Tripods": _PLACEHOLDER_VEHICLE_FIELDS | _LEGACY_STRUCTURE_FIELDS
    | {"DecayStartHours", "DecayDurationHours", "RepairCost", "StructuralIntegrity"},
}

# Bot emplacement base name (without "(Emplaced)") -> source key, where names differ.
SEED_EMPLACEMENT_LINKS = {
    "20mm Anti Infantry Flak Gun (EMG)": "EmplacedInfantryW",
    "68mm Anti-Tank Cannon (EAT)": "EmplacedATW",
}
# Bot tripod key -> source key (bot names are the weapon, source names the tripod).
SEED_TRIPOD_LINKS = {
    "Cutler Foebreaker (Double RPG)": "DeployedRPGTW",
    "Mounted Bonesaw (MBSAW)": "DeployedATRPGTW",
    "Typhon ra.VII (HVATR)": "DeployedATRifleTC",
    "Lamentum (HMG)": "DeployedMGTC",
    "Malone Ratcatcher (HMG)": "DeployedMGTW",
    "Grenade Launcher Tripod": "DeployedGrenadeLauncherTC",
    "Infantry Support Gun (ISG)": "DeployedISG",
    "Wind Sock": "DeployedWindsockT",
}
# Weapons whose Dev Name has no ammo.json entry: AI structure guns.
SEED_AI_WEAPON_LINKS = {
    "ATGT1Ammo": ("ATGunAIT1", "Weapon Damage"),
    "ATGT2Ammo": ("ATGunAIT2", "Weapon Damage"),
    "ATGT3Ammo": ("ATGunAIT3", "Weapon Damage"),
    "RGammo": ("RifleAIT1", "Weapon Damage"),
    "HowitzerAmmo": ("ArtilleryAIT1", "Damage Base Amount"),
    "ATPillboxAmmo": ("ATPillbox", "Weapon Damage"),
    "AI Anti-Air Gun Shell": ("AAGunAI", "Weapon Damage"),
    "Coastal Gun Shell": ("CoastalGun", "Weapon Damage"),
}
# Bunker_piece.json key -> source keys for tiers 1..3 (None = piece doesn't exist).
SEED_BUNKER_SOURCES = {
    **{key: [f"{prefix}T{t}" for t in (1, 2, 3)] for key, prefix in {
        "core": "FortBase", "piece": "Fort", "ramp": "FortRamp", "med": "MedicalRoom",
        "shelter": "FortArtilleryShelter", "rg": "RifleAI", "mg": "MGAI",
        "obs": "ObservationBunker", "atg": "ATGunAI", "hg": "ArtilleryAI",
    }.items()},
    "eng": [None, "EngineRoomT2", "EngineRoomT3"],
    "ammo": [None, "AmmoRoomT2", "AmmoRoomT3"],
    "ic": [None, None, "IntelCenter"],
    "sc": [None, None, "LRArtillery"],
    "ws": [None, None, "WeatherStation"],
    "fortress": [None, None, "FortGarrisonStation"],
    "radar(small)": ["FortRadarT1", "FortRadarT2", "FortRadarT3"],
    "radar(large)": [None, None, "FortLargeRadar"],
    "isg": ["FortISGAIT1", "FortISGAIT2", "FortISGAIT3"],
}


# ---------------------------------------------------------------- value helpers
def to_str(value):
    """Source value -> bot string: None -> "", 5.0 -> "5", 0.30000000000000004 -> "0.3"."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float):
        value = round(value, 6)
        return str(int(value)) if value == int(value) else repr(value)
    return str(value).strip()


def opt_str(value):
    """Like to_str, but None stays None (= "the source has no value")."""
    return None if value is None else to_str(value)


def complement(value):
    """1 - value as a clean decimal string, clamped to [0, 1]; None if missing."""
    if value is None:
        return None
    try:
        d = min(max(Decimal(str(value)), Decimal(0)), Decimal(1))
    except (InvalidOperation, ValueError):
        return None
    s = format(Decimal(1) - d, "f")
    return s.rstrip("0").rstrip(".") if "." in s else s


def enum_value(value):
    """"EArmourType::Tier2Tank" -> "Tier2Tank"."""
    return value.split("::")[-1] if isinstance(value, str) and value else None


def same_value(a, b):
    """Compare two data values, treating "1750" and "1750.0" as equal."""
    try:
        return math.isclose(float(a), float(b), rel_tol=1e-9, abs_tol=1e-9)
    except (TypeError, ValueError):
        return a == b


def first_not_none(*values):
    return next((v for v in values if v is not None), None)


# ---------------------------------------------------------------- source access
class Source:
    def __init__(self, path):
        self.path = Path(path)
        missing = [f for f in REQUIRED_SOURCE_FILES if not (self.path / f"{f}.json").exists()]
        if missing:
            raise SystemExit(f"Source directory {self.path} is missing: {', '.join(missing)}")
        self.files = {f: self._load(f) for f in REQUIRED_SOURCE_FILES}

    def _load(self, name):
        with open(self.path / f"{name}.json", encoding="utf-8") as f:
            return json.load(f)

    def __getitem__(self, name):
        return self.files[name]

    def find_target(self, object_type, dev_name, source_file=None):
        """(file, entity) for a target's dev name, or (None, None)."""
        files = [source_file] if source_file else TARGET_SOURCE_FILES.get(object_type, [])
        for f in files:
            if dev_name in self.files.get(f, {}):
                return f, self.files[f][dev_name]
        return None, None

    def structure(self, dev_name):
        for f in STRUCTURE_FILES:
            if dev_name in self.files[f]:
                return self.files[f][dev_name]
        return None

    def damage_type_of(self, object_path):
        """Damage type blueprint path -> Damage.json row key, e.g. "Explosive"."""
        if not object_path:
            return None
        key = re.sub(r"\.\d+$", "", object_path.rsplit("/", 1)[-1])
        key = key[2:] if key.startswith("BP") else key
        return enum_value(self["damagetypes"].get(key, {}).get("Type (Damage Profile)"))

    def aircraft_of_part(self, part_dev_name):
        """"AircraftBomberCWing" -> ("AircraftBomberC", "Wing"), longest prefix wins."""
        best = max((a for a in self["aircraft"] if part_dev_name.startswith(a)), key=len, default=None)
        return (best, part_dev_name[len(best):]) if best else (None, None)


def mitigation(armour_type, tier=None):
    value = enum_value(armour_type)
    if value is None:
        # T3 AI garrisons have no armour type in the dump; they are tier 3 concrete.
        return "Tier3Structure" if enum_value(tier) in ("T3", "T3AI") else None
    return ARMOUR_TO_MITIGATION.get(value, value)


# ---------------------------------------------------------------- target derivation
def derive_vehicle(s):
    min_pen = s.get("Min Penetration Chance")
    min_pen = None if min_pen is None else ("1" if min_pen == 0 else to_str(min_pen))
    max_pen = complement(s.get("Min Tank Armour Percent"))
    if min_pen is not None and max_pen is not None and Decimal(min_pen) > Decimal(max_pen):
        max_pen = min_pen
    cost = first_not_none(s.get("BMat"), s.get("RMat"))
    return {
        "Name": opt_str(s.get("Name")),
        "Cost": opt_str(cost),
        "Health": opt_str(s.get("Max Health")),
        "Armour Health": opt_str(s.get("TankArmour")),
        "Min Base Penetration Chance": min_pen,
        "Max Base Penetration Chance": max_pen,
        "Mitigation Type": mitigation(s.get("ArmourType")),
        "Disable Level": complement(s.get("MinorDamagePercent")),
        "Repair Cost": opt_str(s.get("Repair Cost")),
        "Slots": opt_str(s.get("ItemHolderCapacity")),
        "Tracks Disable Chance": opt_str(s.get("Disable Chance: Track")),
        "Engine Disable Chance": opt_str(s.get("Disable Chance: Engine")),
        "Main Gun Disable Chance": opt_str(s.get("Disable Chance: Turret1")),
        "Secondary Gun Disable Chance": opt_str(s.get("Disable Chance: Turret2")),
    }


def derive_aircraft_part(dev_name, s, src, aliases_of):
    aircraft, part = src.aircraft_of_part(dev_name)
    out = {
        "Health": opt_str(s.get("Health")),
        "Disable Level": opt_str(s.get("Damaged Threshold")),
        "Repair Cost": opt_str(s.get("Repair Cost")),
    }
    if aircraft:
        name = src["aircraft"][aircraft].get("Name")
        out["Name"] = f"{name} {part}" if name else None
        out["Mitigation Type"] = mitigation(src["vehicles"].get(aircraft, {}).get("ArmourType"))
        aliases = [a.strip() for a in (aliases_of(aircraft) or "").split(";") if a.strip()]
        out["Additional Names"] = ";".join(f"{a} {part}" for a in aliases) or None
    return out


def derive_structure(s):
    return {
        "Health": opt_str(s.get("Max Health")),
        "Mitigation Type": mitigation(s.get("Armour Type"), s.get("Tier")),
        "RepairCost": opt_str(s.get("Repair Cost")),
        "DecayStartHours": opt_str(s.get("Decay Start Hours")),
        "DecayDurationHours": opt_str(s.get("Decay Duration Hours")),
        "StructuralIntegrity": opt_str(s.get("Structural Integrity")),
        "Cost: Rmat": opt_str(s.get("Cost: RMat")),
        "Cost: Bmat": opt_str(s.get("Cost: BMat")),
        "Cost: Concrete": opt_str(s.get("Cost: Concrete")),
        "Cost: Excavation": opt_str(s.get("Cost: Excavation")),
    }


def derive_multitier(s):
    return {
        "Health": opt_str(s.get("Max Health")),
        "RepairCost": opt_str(s.get("Repair Cost")),
        "Bmat cost": opt_str(s.get("Cost: BMat")),
    }


def derive_emplacement(s, emplaced):
    health = first_not_none(s.get("Health"), s.get("Max Health"))
    modifier = s.get("EmplacedIncomingDamageModifier")
    if health is not None and emplaced and modifier:
        # Emplaced guns take only `modifier` of incoming damage = health / modifier.
        health = health / modifier
    cost = first_not_none(s.get("Cost: BMat"), s.get("Cost: RMat"))
    return {
        "Health": opt_str(health),
        "Repair Cost": opt_str(s.get("Repair Cost")),
        "Cost": opt_str(cost),
    }


def derive_tripod(s):
    return {
        "Health": opt_str(s.get("Max Health")),
        "Mitigation Type": mitigation(s.get("Armour Type")),
        "Repair Cost": opt_str(s.get("Repair Cost")),
    }


def derive_target(entry, src, aliases_of):
    """Source-derived fields for one target override entry ({} if it has no source)."""
    object_type, dev_name = entry.get("ObjectType"), entry.get("Dev Name")
    if not dev_name:
        return {}
    file, s = src.find_target(object_type, dev_name, entry.get("_source"))
    if s is None:
        return {}
    if object_type == "Vehicles":
        return derive_vehicle(s)
    if object_type == "Aircraft_Parts":
        return derive_aircraft_part(dev_name, s, src, aliases_of)
    if object_type == "Structures":
        return derive_structure(s)
    if object_type == "Multitier_structures":
        return derive_multitier(s)
    if object_type == "Emplacements":
        return derive_emplacement(s, entry.get("_emplaced", False))
    if object_type == "Tripods":
        return derive_tripod(s)
    return {}


# ---------------------------------------------------------------- weapon derivation
def gun_link(entry, src):
    """(file, key) of the gun that fires this weapon, or (None, None) if nothing links it."""
    if entry.get("Infantry Weapon Dev Name") in src["weapons"]:
        return "weapons", entry["Infantry Weapon Dev Name"]
    if entry.get("Mount Dev Name") in src["mounts"]:
        return "mounts", entry["Mount Dev Name"]
    for field, file in (("Emplacement Dev Name", "structures_emplacements"),
                        ("Tripod Dev Name", "structures_tripods")):
        mount = (src[file].get(entry.get(field)) or {}).get("MountCodeName")
        if mount in src["mounts"]:
            return "mounts", mount
    return None, None


def gun_multiplier(entry, src):
    """(multiplier, where it came from); where is None if nothing links the weapon to a gun."""
    file, key = gun_link(entry, src)
    if file and src[file][key].get("Damage Multiplier") is not None:
        return src[file][key]["Damage Multiplier"], f"{file}.json"
    return 1.0, None


VELOCITY_TAG = re.compile(r"\s*\([+-][\d.]+% (HV|LV)\)$")


def velocity_tag(multiplier):
    """'(+32.5% HV)' / '(-34% LV)' for a gun multiplier; None for x1. Weapon names end in this tag."""
    if abs(multiplier - 1) < 1e-9:
        return None
    return f"({round((multiplier - 1) * 100, 2):+g}% {'HV' if multiplier > 1 else 'LV'})"


def gun_ammo(file, key, src):
    """Ammo dev names the source says this gun fires (empty if it doesn't say)."""
    if file != "mounts":
        return set()
    mount = src["mounts"][key]
    ammo = {mount.get("Ammo Name")} | set(mount.get("Multi Ammo") or [])
    for aircraft in src["aircraft"].values():  # aircraft weapons name their ammo on the aircraft
        for n in (1, 2):
            if aircraft.get(f"Weapon {n} Code Name") == key:
                ammo.add(aircraft.get(f"Weapon {n} Ammo Code Name"))
    return ammo - {None}


def weapon_base(entry, src):
    """(base damage, damage type) from ammo.json or an AI structure; (None, None) if neither."""
    if entry.get("_source_structure"):
        s = src.structure(entry["_source_structure"]) or {}
        return s.get(entry.get("_source_field", "Weapon Damage")), src.damage_type_of(s.get("Damage Type"))
    ammo = src["ammo"].get(entry.get("Dev Name"))
    if ammo:
        return ammo.get("Damage"), src.damage_type_of(ammo.get("Damage Type Object Path"))
    return None, None


def kinetic_factor(entry, damage_type, config):
    extra = set(config.get("kinetic_multiplier_extra_ammo", []))
    if damage_type in KINETIC_DAMAGE_TYPES or entry.get("Dev Name") in extra:
        return KINETIC_DAMAGE_MULTIPLIER
    return 1.0


def derive_weapon(entry, src, config):
    base, damage_type = weapon_base(entry, src)
    effective_type = entry.get("DamageType") or damage_type
    if base is None:
        return {"DamageType": damage_type}
    multiplier, _ = gun_multiplier(entry, src)
    damage = round(base * multiplier * kinetic_factor(entry, effective_type, config), 4)
    return {"Damage": to_str(float(damage)), "DamageType": damage_type}


# ---------------------------------------------------------------- other files
def derive_damage(src, overrides):
    table = {}
    for profile, row in src["damageprofiles"].items():
        out = {"Name": profile}
        for column, value in row.items():
            name = column.removesuffix(" Damage Mitigation").replace(" ", "")
            out[name] = to_str(value)
        out["Nomitigation"] = "0"
        out["ObjectType"] = "Damage"
        table[profile] = out
    for profile, cells in overrides.get("damage", {}).items():
        table.setdefault(profile, {"Name": profile, "ObjectType": "Damage"}).update(cells)
    return table


def derive_bunker_pieces(src, overrides):
    pieces = {}
    for key, spec in overrides.get("bunker_pieces", {}).items():
        out = {"health": [], "si": [], "repair": []}
        for tier, dev_name in enumerate(spec.get("sources", [None] * 3)):
            s = src.structure(dev_name) if dev_name else None
            values = {
                "health": s.get("Max Health") if s else None,
                "si": s.get("Structural Integrity") if s else None,
                "repair": s.get("Repair Cost") if s else None,
            }
            for field in out:
                manual = (spec.get(field) or [None] * 3)[tier]
                # A tier with no source structure doesn't exist: "0".
                out[field].append(manual if manual is not None else to_str(values[field] or 0))
        pieces[key] = out
    return pieces


# ---------------------------------------------------------------- build
def ordered(fields, keep_last=("ObjectType",)):
    keys = [k for k in FIELD_ORDER if k in fields]
    keys += [k for k in fields if k not in keys and k not in keep_last]
    keys += [k for k in keep_last if k in fields]
    return {k: fields[k] for k in keys}


def merge(derived, entry):
    out = {k: v for k, v in derived.items() if v is not None}
    out.update({k: v for k, v in entry.items() if not k.startswith("_")})
    return ordered(out)


def make_alias_lookup(targets_entries):
    by_dev = {e.get("Dev Name"): e.get("Additional Names") for e in targets_entries.values()
              if e.get("ObjectType") == "Vehicles" and e.get("Dev Name")}
    return by_dev.get


# Fields that tie a weapon entry to the platform firing it (infantry weapon, vehicle, ship, mount...).
PLATFORM_LINK_FIELDS = ("Infantry Weapon Dev Name", "Mount Dev Name", "Emplacement Dev Name",
                        "Tripod Dev Name", "Vehicle Dev Name")
# Output fields that decide hit counts: a platform entry folds only when all of them match its base.
FOLD_COMPARE_FIELDS = ("Damage", "DamageType", "Projectiles Per Shot")


def split_aliases(text):
    return [a.strip() for a in (text or "").split(";") if a.strip()]


def fold_platforms(weapons, weapon_overrides):
    """Fold platform entries that hit exactly like their ammo's base entry into that entry.

    A platform entry has a PLATFORM_LINK_FIELDS link; the base entry is the only entry for the same
    ammo Dev Name with no link (and no _source_structure). When every FOLD_COMPARE_FIELDS value
    matches, the platform entry is not written: its Name and Additional Names become aliases of the
    base entry. The override stays in data_manual/, so if the platform's gun multiplier ever changes
    it becomes its own weapon again. Changes `weapons` in place; returns {platform key: base key}.
    """
    def linked(e):
        return any(e.get(f) for f in PLATFORM_LINK_FIELDS)

    bases = defaultdict(list)
    for key, e in weapon_overrides.items():
        if e.get("Dev Name") and not linked(e) and not e.get("_source_structure"):
            bases[e["Dev Name"]].append(key)
    folds = {}
    for key, e in weapon_overrides.items():
        candidates = bases.get(e.get("Dev Name"), [])
        if not linked(e) or e.get("_source_structure") or len(candidates) != 1:
            continue
        base = candidates[0]
        if all(same_value(weapons[key].get(f), weapons[base].get(f)) for f in FOLD_COMPARE_FIELDS):
            folds[key] = base
    for key, base in folds.items():
        platform = weapons.pop(key)
        aliases = split_aliases(weapons[base].get("Additional Names"))
        seen = {a.lower() for a in aliases}
        for alias in [platform.get("Name") or key] + split_aliases(platform.get("Additional Names")):
            if alias.lower() not in seen:
                aliases.append(alias)
                seen.add(alias.lower())
        weapons[base] = ordered({**weapons[base], "Additional Names": ";".join(aliases)})
    return folds


def build(src, overrides, folds=None):
    """The four data/ files. Pass a dict as `folds` to receive fold_platforms' {platform: base}."""
    aliases_of = make_alias_lookup(overrides["targets"])
    # Aircraft parts go last on purpose: fuzzy matching takes the first best-scoring entry, and
    # people rarely mean a part, so "harpy" should land on the aircraft, not "Harpy Wing".
    # (sorted is stable, so everything else keeps the data_manual/ order.)
    entries = sorted(overrides["targets"].items(), key=lambda kv: kv[1].get("ObjectType") == "Aircraft_Parts")
    targets = {key: merge(derive_target(entry, src, aliases_of), entry) for key, entry in entries}
    weapons = {key: merge(derive_weapon(entry, src, overrides.get("config", {})), entry)
               for key, entry in overrides["weapons"].items()}
    folded = fold_platforms(weapons, overrides["weapons"])
    if folds is not None:
        folds.update(folded)
    return {
        "Targets.json": targets,
        "Weapons.json": weapons,
        "Damage.json": derive_damage(src, overrides),
        "Bunker_piece.json": derive_bunker_pieces(src, overrides),
    }


# ---------------------------------------------------------------- seeding
def _emplacement_link(key, entity, src):
    base = re.sub(r"\s*\((Un)?[Ee]mplaced\)\s*$", "", key).strip()
    if base in SEED_EMPLACEMENT_LINKS:
        return SEED_EMPLACEMENT_LINKS[base]
    squash = lambda t: re.sub(r"[^a-z0-9]", "", (t or "").lower())
    matches = [dev for dev, s in src["structures_emplacements"].items()
               if squash(s.get("Name")) and (squash(s["Name"]) in squash(base) or squash(base) in squash(s["Name"]))]
    return matches[0] if len(matches) == 1 else None


def seed_overrides(current, src):
    """Build the data_manual/ overrides from today's data/ so that nothing hand-written is lost."""
    current_targets = current["Targets.json"]
    overrides = {
        "config": {"kinetic_multiplier_extra_ammo": ["AircraftAmmo"]},
        "targets": {}, "weapons": {}, "damage": {}, "bunker_pieces": {},
    }
    aliases_of = make_alias_lookup(current_targets)

    for key, cur in current_targets.items():
        object_type = cur["ObjectType"]
        entry = {"ObjectType": object_type}
        dev_name = cur.get("Dev Name")
        if object_type == "Emplacements":
            dev_name = dev_name or _emplacement_link(key, cur, src)
            entry["_emplaced"] = bool(re.search(r"\(emplaced\)", key, re.I))
        elif object_type == "Tripods":
            dev_name = dev_name or SEED_TRIPOD_LINKS.get(key)
        if dev_name:
            entry["Dev Name"] = dev_name
        derived = derive_target(entry, src, aliases_of)
        for field, value in cur.items():
            if field in ("ObjectType", "Dev Name") or value == "" or field in SEED_DROP_ALWAYS:
                continue
            if derived and (derived.get(field) is not None or field in SEED_DROP.get(object_type, ())):
                continue
            entry[field] = value
        overrides["targets"][key] = entry

    config = overrides["config"]
    for key, cur in current["Weapons.json"].items():
        entry = {f: v for f, v in cur.items() if f not in ("Damage", "DamageType") and v != ""}
        if cur.get("Dev Name") in SEED_AI_WEAPON_LINKS:
            entry["_source_structure"], entry["_source_field"] = SEED_AI_WEAPON_LINKS[cur["Dev Name"]]
        base, damage_type = weapon_base(entry, src)
        if damage_type is None:
            entry["DamageType"] = cur["DamageType"]
        if base is None:
            entry["Damage"] = cur["Damage"]
        elif base:
            _, link = gun_multiplier(entry, src)
            factor = kinetic_factor(entry, entry.get("DamageType") or damage_type, config)
            if (link is None and "_source_structure" not in entry
                    and not same_value(base * factor, cur["Damage"])):
                # Variant with no gun link yet: keep today's Damage until someone links its gun.
                entry["Damage"] = cur["Damage"]
        overrides["weapons"][key] = entry

    for key, sources in SEED_BUNKER_SOURCES.items():
        overrides["bunker_pieces"][key] = {"sources": sources}
    return overrides


# ---------------------------------------------------------------- checks and report
def validate(data):
    errors = []
    damage = data["Damage.json"]
    columns = {c for row in damage.values() for c in row} - {"Name", "ObjectType"}

    def numeric(v):
        try:
            float(v)
            return True
        except (TypeError, ValueError):
            return False

    for file in ("Targets.json", "Weapons.json"):  # parse.py reads every entry's Name
        errors += [f"{file} {key!r}: no Name" for key, e in data[file].items() if not e.get("Name")]
    for key, t in data["Targets.json"].items():
        if not numeric(t.get("Health")):
            errors.append(f"target {key!r}: Health {t.get('Health')!r} is not a number")
        if t.get("ObjectType") != "Multitier_structures" and t.get("Mitigation Type") not in columns:
            errors.append(f"target {key!r}: Mitigation Type {t.get('Mitigation Type')!r} is not a Damage.json column")
        if t.get("ObjectType") in ("Vehicles", "Aircraft_Parts") and not numeric(t.get("Disable Level")):
            errors.append(f"target {key!r}: Disable Level {t.get('Disable Level')!r} is not a number")
        if t.get("ObjectType") == "Multitier_structures" and "Bmat cost" not in t:
            errors.append(f"target {key!r}: Multitier structure needs 'Bmat cost'")
    for key, w in data["Weapons.json"].items():
        if not numeric(w.get("Damage")):
            errors.append(f"weapon {key!r}: Damage {w.get('Damage')!r} is not a number")
        if w.get("DamageType") not in damage:
            errors.append(f"weapon {key!r}: DamageType {w.get('DamageType')!r} is not a Damage.json row")
        if "Projectiles Per Shot" in w and not numeric(w["Projectiles Per Shot"]):
            errors.append(f"weapon {key!r}: Projectiles Per Shot {w['Projectiles Per Shot']!r} is not a number")
    for key, piece in data["Bunker_piece.json"].items():
        if any(len(piece[f]) != 3 for f in ("health", "si", "repair")):
            errors.append(f"bunker piece {key!r}: needs 3 tiers")
    clash = set(data["Targets.json"]) & set(data["Weapons.json"])
    errors += [f"key {k!r} is both a target and a weapon" for k in sorted(clash)]
    return errors


def diff(old, new):
    """Lines describing how one data file changes."""
    lines = []
    added = [k for k in new if k not in old]
    removed = [k for k in old if k not in new]
    if added:
        lines.append(f"- added ({len(added)}): " + ", ".join(added))
    if removed:
        lines.append(f"- removed ({len(removed)}): " + ", ".join(removed))
    dropped = Counter()
    changes = defaultdict(list)
    for key in new:
        if key not in old:
            continue
        o, n = old[key], new[key]
        for field in o:
            if field not in n:
                if o[field] != "":
                    dropped[field] += 1
            elif not same_value(o[field], n[field]):
                changes[field].append(f"{key}: {o[field]!r} -> {n[field]!r}")
        for field in n:
            if field not in o:
                changes[f"{field} (new field)"].append(f"{key}: {n[field]!r}")
    for field, items in changes.items():
        lines.append(f"- `{field}` changed on {len(items)}:")
        lines += [f"    - {item}" for item in items]
    if dropped:
        lines.append("- fields no longer written (non-empty values dropped): "
                     + ", ".join(f"{f} ({n})" for f, n in dropped.most_common()))
    return lines or ["- no changes"]


def unlinked_report(src, overrides):
    """Source entities the bot doesn't use yet, and override links that point nowhere."""
    lines = []
    linked = defaultdict(set)
    for key, e in overrides["targets"].items():
        if e.get("Dev Name"):
            file, s = src.find_target(e["ObjectType"], e["Dev Name"], e.get("_source"))
            if s is None:
                lines.append(f"- target {key!r}: Dev Name {e['Dev Name']!r} not found in source (kept from overrides)")
            else:
                linked["structures" if file in STRUCTURE_FILES else file].add(e["Dev Name"])
        else:
            lines.append(f"- target {key!r}: no Dev Name, fully manual")
    for key, e in overrides["weapons"].items():
        base, _ = weapon_base(e, src)
        if base is None:
            lines.append(f"- weapon {key!r}: Dev Name {e.get('Dev Name')!r} has no ammo/structure source, Damage is manual")
        elif not e.get("_source_structure"):
            file, gun = gun_link(e, src)
            fires = gun_ammo(file, gun, src) if file else set()
            if fires and e.get("Dev Name") not in fires:
                lines.append(f"- weapon {key!r}: linked gun {gun!r} fires {sorted(fires)}, not {e.get('Dev Name')!r}")
            expected = velocity_tag(gun_multiplier(e, src)[0])
            actual = VELOCITY_TAG.search(key)
            if (actual.group(0).strip() if actual else None) != expected:
                lines.append(f"- weapon {key!r}: name should end in {expected!r} (gun multiplier)"
                             if expected else f"- weapon {key!r}: name has a velocity tag but the gun multiplier is x1")
        if e.get("Dev Name") in src["ammo"]:
            linked["ammo"].add(e["Dev Name"])
        if e.get("_source_structure"):
            linked["structures"].add(e["_source_structure"])
    for spec in overrides.get("bunker_pieces", {}).values():
        linked["structures"].update(d for d in spec.get("sources", []) if d)
    lines.append("")
    lines.append("Source entities not in the bot (add an override to include one):")
    candidates = {
        "vehicles": lambda s: s.get("Name") is not None,
        "aircraft_parts": lambda s: s.get("Health"),
        "structures_emplacements": lambda s: True,
        "structures_tripods": lambda s: True,
        "ammo": lambda s: s.get("Damage"),
        **{f: lambda s: s.get("Max Health") for f in STRUCTURE_FILES},
    }
    for file, wanted in candidates.items():
        new = [f"{dev} ({s.get('Name')})" for dev, s in src[file].items()
               if dev not in linked["structures" if file in STRUCTURE_FILES else file] and wanted(s)]
        if new:
            lines.append(f"- {file} ({len(new)}): " + ", ".join(new))
    return lines


# ---------------------------------------------------------------- io
# data_manual/ file -> section of the in-memory overrides dict.
MANUAL_FILES = {
    "Targets.json": "targets",
    "Weapons.json": "weapons",
    "Damage.json": "damage",
    "Bunker_piece.json": "bunker_pieces",
    "config.json": "config",
}
REQUIRED_MANUAL_FILES = ("Targets.json", "Weapons.json")


def read_overrides(manual_dir):
    """Overrides from data_manual/, or None if none of its files exist yet."""
    present = [name for name in MANUAL_FILES if (manual_dir / name).exists()]
    if not present:
        return None
    missing = [name for name in REQUIRED_MANUAL_FILES if name not in present]
    if missing:
        raise SystemExit(f"{manual_dir} is missing {', '.join(missing)}; "
                         "restore it, or remove all overrides files to re-seed.")
    return {section: read_json(manual_dir / name) if name in present else {}
            for name, section in MANUAL_FILES.items()}


def write_overrides(manual_dir, overrides):
    manual_dir.mkdir(parents=True, exist_ok=True)
    for name, section in MANUAL_FILES.items():
        write_json(manual_dir / name, overrides.get(section, {}))


def read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def write_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4, ensure_ascii=False)
        f.write("\n")


def main(argv=None):
    repo = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("source", help="directory with the datamine JSON files")
    parser.add_argument("--data-dir", default=repo / "data", type=Path)
    parser.add_argument("--manual-dir", default=repo / "data_manual", type=Path,
                        help="directory with the hand-maintained overrides files")
    parser.add_argument("--report", default=repo / "tmp" / "data_update_report.md", type=Path)
    parser.add_argument("--dry-run", action="store_true", help="write only the report")
    parser.add_argument("--game-version", help="set data/version.json 'game', e.g. U67")
    parser.add_argument("--bot-version", help="set data/version.json 'bot', e.g. 0.8.67")
    args = parser.parse_args(argv)

    data_dir = args.data_dir
    src = Source(args.source)
    current = {name: read_json(data_dir / name)
               for name in ("Targets.json", "Weapons.json", "Damage.json", "Bunker_piece.json")}

    overrides = read_overrides(args.manual_dir)
    seeded = overrides is None
    if seeded:
        overrides = seed_overrides(current, src)
    folds = {}
    new = build(src, overrides, folds)
    errors = validate(new)

    report = [f"# Data update from `{args.source}`", ""]
    if seeded:
        report += [f"Seeded `{args.manual_dir}` from the current data files.", ""]
    if errors:
        report += ["## Errors (nothing written)", ""] + [f"- {e}" for e in errors] + [""]
    for name in new:
        report += [f"## {name}", ""] + diff(current[name], new[name]) + [""]
    report += ["## Links", ""] + unlinked_report(src, overrides) + [""]
    report += (["## Folded platform weapons", "",
                "Same damage as their ammo's base entry, so written as aliases of it:", ""]
               + [f"- {key!r} -> {base!r}" for key, base in folds.items()] + [""]) if folds else []
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text("\n".join(report), encoding="utf-8")

    summary = {name: sum(1 for line in diff(current[name], new[name]) if line.startswith("- `"))
               for name in new}
    print(f"Report: {args.report}")
    print("Fields changed per file: " + ", ".join(f"{k} {v}" for k, v in summary.items()))
    if errors:
        print(f"{len(errors)} validation error(s), nothing written. First ones:", file=sys.stderr)
        for e in errors[:10]:
            print(f"  {e}", file=sys.stderr)
        return 1
    if args.dry_run:
        print("Dry run: nothing written.")
        return 0

    if seeded:
        write_overrides(args.manual_dir, overrides)
        print(f"Wrote overrides to {args.manual_dir}")
    for name, content in new.items():
        write_json(data_dir / name, content)
    if args.game_version or args.bot_version:
        version = read_json(data_dir / "version.json")
        version["game"] = args.game_version or version["game"]
        version["bot"] = args.bot_version or version["bot"]
        write_json(data_dir / "version.json", version)
    print(f"Updated {', '.join(new)} in {data_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
