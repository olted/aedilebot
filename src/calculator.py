import math
import re
import parse
import utils
import fuzzy as fuzz
import errors


def calculate_hits_to_reach_health(health, damage):
    return math.ceil(float(health) / damage)


def volley_note(weapon, hits):
    """' (21 volleys of 3)' for weapons that fire several projectiles per trigger pull, else ''.

    hits is what the calculators return: a number, "N to M", or the per-tier multitier string.
    The hit maths stays per projectile (each one is mitigated separately); this only adds the
    trigger-pull count next to it."""
    try:
        per_shot = int(float(weapon.get("Projectiles Per Shot") or 1))
    except ValueError:
        return ""
    if per_shot <= 1:
        return ""
    # every hit count in the string, but not the "1" in "(Tier 1)"
    volleys = re.sub(r"(?<!Tier )\b\d+\b", lambda m: str(math.ceil(int(m.group()) / per_shot)), str(hits))
    volleys = re.sub(r"\b(\d+) to \1\b", r"\1", volleys)  # "5 to 5" -> "5"
    noun = "volley" if volleys == "1" else "volleys"
    return f" ({volleys} {noun} of {per_shot})"


class DamageCalculator:
    def __init__(self, weapon_name, target_name, args=None, weapon_name2=None, weapon1_hits=None):
        self.weapon_name = weapon_name
        self.target_name = target_name
        self.weapon_name2 = weapon_name2
        self.weapon1_hits = weapon1_hits
        self.weapon = parse.weapons[weapon_name]
        if target_name == "meta":
            self.target = "meta"
            self.target_type = "Structures"
            self.health = None
        else:
            self.target = parse.targets[target_name]

            self.target_type = self.target["ObjectType"]
            self.health = float(self.target["Health"])
        self.damage_value = float(self.weapon["Damage"])
        self.damage_type = dict(parse.damages[self.weapon['DamageType']])
        self.max_hits_to_kill = -1
        self.min_real_damage = -1
        self.shelters = 0

        self.mitigation_type = None
        self.dmg_multiplier = None

        self.location_name = None
        self.emplaced = None
        self.veterancy = None
        self.devastation = None

        if args is not None:
            if "location_name" in args:
                self.location_name = args["location_name"]
            if "emplaced" in args:
                self.emplaced = args["emplaced"]
            if "veterancy" in args:
                self.veterancy = args["veterancy"]
            if "devastation" in args:
                self.devastation = args["devastation"]
            if "bunker_spec" in args:
                # set health and mitigation
                if "red" not in args["bunker_spec"] or "green" not in args["bunker_spec"] or args["bunker_spec"]["red"] == -1 or args["bunker_spec"]["green"] == -1:
                    # add estimates if red or green dots are not specified
                    if "red" in args["bunker_spec"] and not args["bunker_spec"]["red"] == -1:
                        args["bunker_spec"]["green"] = (args["bunker_spec"]["size"]*4 - args["bunker_spec"]["red"]) // 2
                    elif "green" in args["bunker_spec"] and not args["bunker_spec"]["green"] == -1:
                        args["bunker_spec"]["red"] = args["bunker_spec"]["size"]*4 - (args["bunker_spec"]["green"] * 2)
                    else:
                        args["bunker_spec"] |= self.estimate_red_green(args["bunker_spec"]["size"])
                    self.estimated = True
                else:
                    self.estimated = False
                if "shelter" in args["bunker_spec"]:
                    self.shelters = args["bunker_spec"]["shelter"]
                self.health = self.calculate_bunker_health(args["bunker_spec"])
                self.breachable_health = self.calculate_breachable_health()
                self.dmg_multiplier = self.get_bunker_wet_multipler(args["bunker_spec"]["wet"])
                self.repair_cost = self.calculate_bunker_repair(args["bunker_spec"])
                self.bunker_string = self.get_bunker_string(args["bunker_spec"])

    def get_bunker_string(self, bunker_spec):
        # TODO descriptor for bunker piece for printing
        tier_words = {1: "tier 1", 2: "tier 2", 3: "tier 3"}
        ret = None
        mod_str = ""
        for mod in bunker_spec:
            if mod in parse.bunker_stats and bunker_spec[mod] != 0:
                mod_str += str(bunker_spec[mod]) + " " + mod + ", " 
            if mod == "red" or mod == "green":
                mod_str += str(bunker_spec[mod]) + " " + mod + ", " 
        mod_str = "(" + tier_words[bunker_spec["tier"]] + ", " + str(bunker_spec["size"]) + " pieces, " + mod_str[:-2] + ")"
        repair_ratio = f"{self.health/self.repair_cost:.2f}" 
        breachable_percent = f"{(1-self.si)*100:.2f}" 
        health_and_repair = "**" + str(math.ceil(self.health)) + " health** ("+ breachable_percent +"% breachable) and **" +  str(math.ceil(self.repair_cost)) + " bmat repair cost** (" + repair_ratio + " health/bmat)"
        ret = " with " + health_and_repair + " " + mod_str
        if 0 <= bunker_spec["wet"] < 24:
            ret = " that is " + str(bunker_spec["wet"]) + " hour wet" + ret
        if self.estimated:
            ret += " (red or green estimated due to not being specified)"
        return ret

    # Estimate number of red and green dots for a bunker piece
    # In case of imperfect rectangles, it will estimate more red.
    def estimate_red_green(self, piece_num):
        
        width = math.isqrt(piece_num)
        height = math.ceil(piece_num / width)

        external_edges = 2 * (width + height)
        total_edges = 4 * piece_num
        internal_edges = (total_edges - external_edges) // 2

        return {
            'green': internal_edges,
            'red': external_edges
        }

    def get_bunker_wet_multipler(self, hours):
        if hours == 0:
            return 10
        return max(min(24/hours, 10), 1)
    
    def calculate_bunker_health(self, bunker_spec):
        tier_to_mitigation = {0:"Tier1Structure", 1:"Tier2Structure", 2:"Tier3Structure"}
        empty = bunker_spec["size"] # number of empty bunker pieces
        tier = bunker_spec["tier"] - 1 # zero indexing
        raw_health = 0
        si = 1
        for mod in bunker_spec:
            if mod in parse.bunker_stats:
                raw_health += float(parse.bunker_stats[mod]["health"][tier]) * bunker_spec[mod]
                empty -= bunker_spec[mod]
                si *= float(parse.bunker_stats[mod]["si"][tier]) ** bunker_spec[mod]
        raw_health += float(parse.bunker_stats["piece"]["health"][tier]) * empty
        si *= float(parse.bunker_stats["piece"]["si"][tier]) ** empty
        if bunker_spec["size"] == 1:
            si = 1
        self.mitigation_type = tier_to_mitigation[tier]
        if (bunker_spec["green"]+bunker_spec["red"]) > 0:
            si = si + min(si, 0.15*bunker_spec["green"]/(bunker_spec["green"]+bunker_spec["red"]))
        self.si = si
        self.raw_health = raw_health
        return raw_health*si
    
    def calculate_breachable_health(self):
        return self.raw_health * (1-self.si)

    def calculate_bunker_repair(self, bunker_spec):
        repair = 0
        empty = bunker_spec["size"] # number of empty bunker pieces
        tier = bunker_spec["tier"] - 1 # zero indexing
        for mod in bunker_spec:
            if mod in parse.bunker_stats:
                repair += float(parse.bunker_stats[mod]["repair"][tier]) * bunker_spec[mod]
                empty -= bunker_spec[mod]
        repair += float(parse.bunker_stats["piece"]["repair"][tier]) * empty
        return repair
        

    def calculate_damage(self, mitigation_type=None):
        if mitigation_type is None:
            if self.mitigation_type:
                mitigation_type = self.mitigation_type
            else:
                mitigation_type = self.target["Mitigation Type"]
        mitigation_value = self.damage_type[mitigation_type]
        # Here later we can do entrenchment bonus or etc
        real_damage = float(self.damage_value * float((1 - float(mitigation_value))))
        if self.dmg_multiplier is not None:
            real_damage *= self.dmg_multiplier

        if real_damage == 0:
            raise ZeroDivisionError(
                f"This weapon ({self.weapon_name}) does no damage to this entity ({self.target_name})."
            )
        
        if self.shelters > 0 and (self.damage_type["Name"] == "HighExplosive" or self.damage_type["Name"] == "IncendiaryHighExplosive"):
            mitigation_bonus = self.get_shelter_bonus(self.shelters)
            max_mitigation_value = float(self.damage_type[mitigation_type]) + mitigation_bonus
            self.min_real_damage = math.ceil(float(self.damage_value * float((1 - max_mitigation_value))))
        return math.ceil(real_damage)
    
    def get_shelter_bonus(self, shelters):
        shelters = min(9,shelters)
        bonus = 0.15
        total = 0
        for i in range(shelters):
            total += bonus
            bonus /= 4
        return total

    def get_disable_health(self):
        try:
            return self.health * (1.005 - float(self.target["Disable Level"]))
        except (KeyError, TypeError, ValueError):
            # missing or blank "Disable Level" in the data
            raise errors.InvalidTypeError(
                self.target_name,
                f"no disable threshold found for {self.target_name} during disable calculation. Please contact the developers."
            ) from None

    # returns rounded up hits to kill or a range of hits to kill for any non-kinetic damage
    # this is due to foxhole having inconsistency for impact fuse (non-hitscan) weapons, which can lower damage done as low as around 95%
    def general_damage_calculator(self):
        max_damage = self.calculate_damage()
        min_hits_to_kill = calculate_hits_to_reach_health(self.health, max_damage)
        if self.min_real_damage > 0:
            self.max_hits_to_kill = calculate_hits_to_reach_health(self.health, self.min_real_damage)
        utils.debug_summary(self.weapon_name, self.target_name, max_damage, min_hits_to_kill)
        # consider low roll possibility and shelters
        if self.weapon['Dev Name'] in ["ATRPGLightCAmmo", "ATRPGAmmo", "ATRPGIndirectAmmo", "RpgAmmo", "HELaunchedGrenade", "ATLaunchedGrenadeW", "ATGrenadeW", "StickyBomb", "MortarTankAmmo", "HEGrenade"]:
            self.max_hits_to_kill = max(self.max_hits_to_kill, calculate_hits_to_reach_health(self.health, max_damage*0.94))
        if self.max_hits_to_kill > min_hits_to_kill:
            return f"{min_hits_to_kill} to {self.max_hits_to_kill}" if min_hits_to_kill < self.max_hits_to_kill else min_hits_to_kill
        return min_hits_to_kill

    def multitier_damage_calculator(self):
        if self.damage_type == "BPDemolitionDamageType":
            return f"{calculate_hits_to_reach_health(self.health, self.calculate_damage('Tier3GarrisonHouse'))}"

        t = [calculate_hits_to_reach_health(self.health, self.calculate_damage("Tier1GarrisonHouse")),
             calculate_hits_to_reach_health(self.health, self.calculate_damage("Tier2GarrisonHouse")),
             calculate_hits_to_reach_health(self.health, self.calculate_damage("Tier3GarrisonHouse"))]
        return f"{t[0]} (Tier 1) {t[1]} (Tier 2) {t[2]} (Tier 3)"

    def get_kill_calculation(self):
        if self.target_type == "Vehicles" or self.target_type == "Aircraft_Parts":
            hits_to_kill = self.general_damage_calculator()  # vehicle_damage_calculator()
        elif self.target_type == "Multitier_structures":
            hits_to_kill = self.multitier_damage_calculator()
        elif self.target_type == "Emplacements":
            hits_to_kill = self.general_damage_calculator()  # emplacement_damage_calculator()
        elif self.target_type == "Tripods" or self.target_type == "Structures":
            hits_to_kill = self.general_damage_calculator()
        else:
            raise errors.InvalidTypeError(self.target_name,
                                       "There was an unexpected error trying to find the entity. Please contact the "
                                       "developers.")
        
        if self.location_name:
            name = f"{utils.clean_capitalize(self.location_name)} ({self.target_name})"
        else:
            name = self.target_name

        

        ret_str = f"It takes {hits_to_kill} {self.weapon_name}{volley_note(self.weapon, hits_to_kill)} to kill a {name}"
        if self.target == "meta":
            ret_str += self.bunker_string
        return ret_str
    
    def multitier_custom_kill_calculator(self):
        # remaining health after weapon1 differs per tier, so work out each tier on its own
        mitigations = ("Tier1GarrisonHouse", "Tier2GarrisonHouse", "Tier3GarrisonHouse")
        remaining = [self.health - self.weapon1_hits * self.calculate_damage(m) for m in mitigations]
        self.weapon = parse.weapons[self.weapon_name2]
        self.damage_value = float(self.weapon["Damage"])
        self.damage_type = dict(parse.damages[self.weapon['DamageType']])
        hits = [calculate_hits_to_reach_health(health, self.calculate_damage(m)) if health > 0 else 0
                for health, m in zip(remaining, mitigations)]
        return f"{hits[0]} (Tier 1) {hits[1]} (Tier 2) {hits[2]} (Tier 3)"

    def get_custom_kill_calculation(self):
        if self.target_type == "Multitier_structures":
            hits_to_kill = self.multitier_custom_kill_calculator()
            name = f"{utils.clean_capitalize(self.location_name)} ({self.target_name})" if self.location_name else self.target_name
            return (f"It takes {hits_to_kill} {self.weapon_name2}{volley_note(self.weapon, hits_to_kill)}"
                    f" to kill a {name} after {self.weapon1_hits} {self.weapon_name} hits.")

        remaining_health = self.health - self.weapon1_hits * self.calculate_damage()
        if remaining_health <= 0:
            return self.get_kill_calculation()
        
        # set weapon2 for remaining health
        self.health = remaining_health
        self.weapon = parse.weapons[self.weapon_name2]
        self.damage_value = float(self.weapon["Damage"])
        self.damage_type = parse.damages[self.weapon['DamageType']]
        
        if self.target_type == "Vehicles" or self.target_type == "Aircraft_Parts":
            hits_to_kill = self.general_damage_calculator()  # vehicle_damage_calculator()
        elif self.target_type == "Multitier_structures":
            hits_to_kill = self.multitier_damage_calculator()
        elif self.target_type == "Emplacements":
            hits_to_kill = self.general_damage_calculator()  # emplacement_damage_calculator()
        elif self.target_type == "Tripods" or self.target_type == "Structures":
            hits_to_kill = self.general_damage_calculator()
        else:
            raise errors.InvalidTypeError(self.target_name,
                                       "There was an unexpected error trying to find the entity. Please contact the "
                                       "developers.")

        if self.location_name:
            name = f"{utils.clean_capitalize(self.location_name)} ({self.target_name})"
        else:
            name = self.target_name

        ret_str = f"It takes {hits_to_kill} {self.weapon_name2}{volley_note(self.weapon, hits_to_kill)} to kill a {name} after {self.weapon1_hits} {self.weapon_name} hits."
        if self.target == "meta":
            ret_str += self.bunker_string
        return ret_str

    def get_disable_calculation(self):
        if self.target_type != "Vehicles" and self.target_type != "Aircraft_Parts":
            raise errors.InvalidTypeError(self.target_name)
        final_damage = self.calculate_damage()
        min_hits_to_disable = calculate_hits_to_reach_health(self.get_disable_health(), final_damage)
        # consider low roll possibility
        if self.weapon['DamageType'] in ["AntiTankExplosive", "Explosive", "HighExplosive", "ArmourPiercing", "Demolition"]:
            max_hits = calculate_hits_to_reach_health(self.get_disable_health(), final_damage*0.95)
            min_hits_to_disable = f"{min_hits_to_disable} to {max_hits}" if min_hits_to_disable < max_hits else min_hits_to_disable
        utils.debug_summary(self.weapon_name, self.target_name, final_damage, min_hits_to_disable)
        return (f"It takes {min_hits_to_disable} {self.weapon_name}{volley_note(self.weapon, min_hits_to_disable)}"
                f" to disable a {self.target_name}")


# general logic functions

# Made them return tuple of (boolean, str)
# If boolean is true, result was successful and str contains result.
# If boolean is false, result was unsuccessful and str contains error message
def general_kill_handler(weapon_fuzzy_name, target_fuzzy_name):
    if (result := easter_egg_check(weapon_fuzzy_name,target_fuzzy_name)) is not None:
        return result

    args = None
    if weapon_fuzzy_name in parse.weapons_dictionary:
        weapon_name = parse.weapons_dictionary[weapon_fuzzy_name]
    else:
        weapon_name = fuzz.fuzzy_match_weapon_name(weapon_fuzzy_name)

    if target_fuzzy_name in parse.targets_dictionary:
        target_name = parse.targets_dictionary[target_fuzzy_name]
        #if we did direct hit, we dont have to search for other tokens
        if parse.check_if_location_name(target_fuzzy_name):
            args = {"location_name": target_fuzzy_name}
    else:
        target_name, args = fuzz.fuzzy_match_target_name(target_fuzzy_name)

    return DamageCalculator(weapon_name, target_name, args).get_kill_calculation()

def custom_kill_handler(weapon_fuzzy_name1, weapon1_hits, weapon_fuzzy_name2, target_fuzzy_name):
    args = None
    if weapon_fuzzy_name1 in parse.weapons_dictionary:
        weapon_name1 = parse.weapons_dictionary[weapon_fuzzy_name1]
    else:
        weapon_name1 = fuzz.fuzzy_match_weapon_name(weapon_fuzzy_name1)

    if weapon_fuzzy_name2 in parse.weapons_dictionary:
        weapon_name2 = parse.weapons_dictionary[weapon_fuzzy_name2]
    else:
        weapon_name2 = fuzz.fuzzy_match_weapon_name(weapon_fuzzy_name2)

    if target_fuzzy_name in parse.targets_dictionary:
        target_name = parse.targets_dictionary[target_fuzzy_name]
        #if we did direct hit, we dont have to search for other tokens
        if parse.check_if_location_name(target_fuzzy_name):
            args = {"location_name": target_fuzzy_name}
    else:
        target_name, args = fuzz.fuzzy_match_target_name(target_fuzzy_name)

    return DamageCalculator(weapon_name1, target_name, args, weapon_name2, weapon1_hits).get_custom_kill_calculation()

def general_disable_handler(weapon_fuzzy_name, target_fuzzy_name):
    args = None
    if weapon_fuzzy_name in parse.weapons_dictionary:
        weapon_name = parse.weapons_dictionary[weapon_fuzzy_name]
    else:
        weapon_name = fuzz.fuzzy_match_weapon_name(weapon_fuzzy_name)

    if target_fuzzy_name in parse.vehicle_dictionary:
        target_name = parse.vehicle_dictionary[target_fuzzy_name]
    else:
        target_name, args = fuzz.fuzzy_match_target_name(target_fuzzy_name, parse.vehicle_dictionary)

    return DamageCalculator(weapon_name, target_name, args).get_disable_calculation()

def general_dehusk_handler(weapon_fuzzy_name, target_fuzzy_name):
    args = None
    if weapon_fuzzy_name in parse.weapons_dictionary:
        weapon_name = parse.weapons_dictionary[weapon_fuzzy_name]
    else:
        weapon_name = fuzz.fuzzy_match_weapon_name(weapon_fuzzy_name)

    if target_fuzzy_name in parse.husk_dictionary:
        target_name = parse.husk_dictionary[target_fuzzy_name]
    else:
        target_name, args = fuzz.fuzzy_match_target_name(target_fuzzy_name, parse.husk_dictionary)

    return DamageCalculator(weapon_name, target_name, args).get_kill_calculation()

def check_bunker_spec_tiers(bunker_spec):
    """Raise BunkerSpecParseError if a piece is used at a tier it doesn't exist at (health 0 there)."""
    tier = bunker_spec["tier"]
    missing = [mod for mod, count in bunker_spec.items()
               if count and mod in parse.bunker_stats
               and float(parse.bunker_stats[mod]["health"][tier - 1]) == 0]
    if missing:
        lines = []
        for mod in missing:
            tiers = [f"T{i + 1}" for i, h in enumerate(parse.bunker_stats[mod]["health"]) if float(h) != 0]
            lines.append(f"`{mod}` only exists at {'/'.join(tiers)}")
        raise errors.BunkerSpecParseError(
            str(bunker_spec),
            message=f"Invalid bunker specification for a tier {tier} bunker: " + "; ".join(lines) + "."
                    + (" (Plain \"radar\" means the large radar; say \"small radar\" for the radar garrison.)"
                       if "radar(large)" in missing else ""),
        )


def general_bunker_kill_handler(weapon_fuzzy_name, target_fuzzy_name):
    args = {}
    if weapon_fuzzy_name in parse.weapons_dictionary:
        weapon_name = parse.weapons_dictionary[weapon_fuzzy_name]
    else:
        weapon_name = fuzz.fuzzy_match_weapon_name(weapon_fuzzy_name)
    
    target_name = "meta"
    args["bunker_spec"] = parse.get_bunker_spec(target_fuzzy_name)
    if args["bunker_spec"] == None:
        raise errors.BunkerSpecParseError(target_fuzzy_name)
    check_bunker_spec_tiers(args["bunker_spec"])

    return DamageCalculator(weapon_name, target_name, args).get_kill_calculation()

def command_bunker_kill_handler(weapon_fuzzy_name, bunker_spec):
    args = {}
    if weapon_fuzzy_name in parse.weapons_dictionary:
        weapon_name = parse.weapons_dictionary[weapon_fuzzy_name]
    else:
        weapon_name = fuzz.fuzzy_match_weapon_name(weapon_fuzzy_name)
    
    target_name = "meta"
    args["bunker_spec"] = bunker_spec
    check_bunker_spec_tiers(bunker_spec)

    return DamageCalculator(weapon_name, target_name, args).get_kill_calculation()


def _percent(entity, key):
    """A 0-1 chance field as a whole-number percent, or "" if it is missing or blank."""
    try:
        return int(float(entity[key]) * 100)
    except (KeyError, TypeError, ValueError):
        return ""


def statsheet_handler(entity_name):
    """Return the stats for /statsheet as a tuple whose layout depends on the entity type.

    Raises errors.EntityNotFoundError if the name matches nothing that can be shown.
    """
    match = fuzz.fuzzy_match_any(entity_name)  # raises EntityNotFoundError itself on no match
    canonical_name = match["max_value"]

    if match["type"] == "Weapons":
        weapon = parse.weapons[canonical_name]
        return weapon["ObjectType"], weapon["Name"], weapon["Damage"], weapon["DamageType"]

    entity = parse.targets[canonical_name]
    kind = entity["ObjectType"]

    if kind == "Structures":
        # 0 type, 1 name, 2 health, 3 mitigation, 4 repair cost, 5 decay start, 6 decay duration
        return (
            kind,
            entity["Name"],
            entity["Health"],
            entity["Mitigation Type"],
            entity.get("RepairCost", ""),
            entity.get("DecayStartHours", ""),
            entity.get("DecayDurationHours", ""),
        )

    if kind in ("Vehicles", "Aircraft_Parts", "Emplacements", "Tripods"):
        # 0 type, 1 name, 2 health, 3 mitigation, 4 min pen %, 5 max pen %, 6 armour health,
        # 7 reload, 8 main weapon, 9 turret disable %, 10 tracks disable %
        return (
            kind,
            entity["Name"],
            entity["Health"],
            entity["Mitigation Type"],
            _percent(entity, "Min Base Penetration Chance"),
            _percent(entity, "Max Base Penetration Chance"),
            entity.get("Armour Health") or "0",
            entity.get("Reload time (pre-reload+reload) (magazine size) (artillery spread?)", ""),
            entity.get("Main Weapon (damage bonus)(max range, reach)(artillery range)", ""),
            _percent(entity, "Main Gun Disable Chance"),
            _percent(entity, "Tracks Disable Chance"),
        )

    if kind == "Multitier_structures":
        return kind, entity["Name"], entity["Health"], entity["Bmat cost"], entity.get("RepairCost", "")

    raise errors.EntityNotFoundError(entity_name)

# whimsy
def easter_egg_check(weapon_fuzzy_name, target_fuzzy_name):
    easter_eggs = [
        ("Watch Tower", "Scout Plane", 1, 95)
    ]
    for weapon, target, hits, threshold in easter_eggs:
        if fuzz.normalized_ratio_equal(weapon_fuzzy_name,weapon,threshold) and fuzz.normalized_partial_ratio_equal(target_fuzzy_name,target,threshold):
            return f"It takes {hits} {weapon} to kill a {target}"
    return None

#                                                .--.
#                                                `.  \
#                                                  \  \
#                                                   .  \
#                                                   :   .
#                                                   |    .
#                                                   |    :
#                                                   |    |
#   ..._  ___                                       |    |
#  `."".`''''""--..___                              |    |
#  ,-\  \             ""-...__         _____________/    |
#  / ` " '                    `""""""""                  .
#  \                                                      L
#  (>                                                      \
# /                                                         \
# \_    ___..---.                                            L
#   `--'         '.                                           \
#                  .                                           \_
#                 _/`.                                           `.._
#              .'     -.                                             `.
#             /     __.-Y     /''''''-...___,...--------.._            |
#            /   _."    |    /                ' .      \   '---..._    |
#           /   /      /    /                _,. '    ,/           |   |
#           \_,'     _.'   /              /''     _,-'            _|   |
#                   '     /               `-----''               /     |
#                   `...-'                                       `...-'
