"""Behaviour tests for AedileBot: questions, bunkers, statsheets and game-data consistency.
tests written with assistance from claude, reviewed manually by glowdust

Run from the repo root:

    pip install pytest
    python -m pytest tests -q

Expected values are derived from the data files rather than hard-coded, so these keep
passing after a normal game-data update. If one fails after an update, look at the data.
"""
import math
import os
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
os.chdir(ROOT)  # parse.py loads data/ relative to the working directory

import main  # noqa: E402,F401  (same import order as production)
import bot  # noqa: E402
import calculator  # noqa: E402
import parse  # noqa: E402


@pytest.fixture(autouse=True)
def _keep_repo_clean(tmp_path, monkeypatch):
    # bot.log_error() appends to error_log.txt in the working directory
    monkeypatch.chdir(tmp_path)


def ask(text):
    """What the bot replies to a typed question (None if it ignores the message)."""
    return bot.handle_response(text)


def hits(answer):
    """The (lowest) hit count in an 'It takes N ...' answer."""
    return int(re.match(r"It takes (\d+)", answer).group(1))


def is_number(value):
    try:
        float(value)
        return True
    except (TypeError, ValueError):
        return False


# ------------------------------------------------------------------ core damage math
def test_kill_matches_hand_calculation():
    weapon = parse.weapons[parse.weapons_dictionary["75mm"]]
    target = parse.targets[parse.targets_dictionary["silverhand"]]
    mitigation = float(parse.damages[weapon["DamageType"]][target["Mitigation Type"]])
    per_hit = math.ceil(float(weapon["Damage"]) * (1 - mitigation))
    expected = math.ceil(float(target["Health"]) / per_hit)
    assert hits(ask("how many 75mm to kill silverhand")) == expected


@pytest.mark.parametrize(
    "phrasing",
    [
        "How many 75mm to kill silverhand",
        "how much 75mm to destroy silverhand",
        "HOW MANY 75MM TO KILL SILVERHAND",
        "how many 75mm to kill silverhnd",  # typo is fuzzy-matched
    ],
)
def test_phrasing_case_and_typos_give_the_same_answer(phrasing):
    assert ask(phrasing) == ask("how many 75mm to kill silverhand")


def test_town_names_resolve_to_a_base():
    name = next(n for n, kind in parse.locations_dictionary.items() if kind.startswith("Town Center"))
    answer = ask(f"how many 150mm to kill {name}")
    assert name.lower() in answer.lower() and "(Tier 3)" in answer


# ---------------------------------------------------------- disable / dehusk / commands
def test_disable_and_dehusk():
    assert re.match(r"It takes \d+( to \d+)? 68mm to disable a ", ask("how many 68mm to disable HTD"))
    dehusk = ask("how many 40mm to dehusk bt pad")
    assert dehusk.startswith("It takes") and dehusk.endswith("Husk")


def test_slash_commands_use_the_same_logic_as_typed_questions():
    assert bot.handle_response_inner("75mm", "silverhand", "q") == ask("how many 75mm to kill silverhand")
    assert bot.handle_response_inner("68mm", "htd", "q", "disable") == ask("how many 68mm to disable htd")
    assert bot.handle_response_inner("40mm", "bt pad", "q", "dehusk") == ask("how many 40mm to dehusk bt pad")
    custom = bot.handle_response_inner("75mm", "silverhand", "q", "custom_kill", 1, "40mm")
    assert custom.startswith("It takes") and "after 1 75mm hits" in custom


def test_custom_kill_on_multitier_structure_gives_one_result_per_tier():
    # multitier targets have no single Mitigation Type: weapon1's damage and the leftover health are per tier
    custom = bot.handle_response_inner("hydra whisper", "safehouse", "q", "custom_kill", 3, "mammon")
    assert re.fullmatch(r"It takes \d+ \(Tier 1\) \d+ \(Tier 2\) \d+ \(Tier 3\) .+ to kill a Safe House after 3 .+ hits\.", custom), custom


def test_multi_projectile_weapon_also_reports_volleys():
    # the Bastard fires 3 White Arrows per trigger pull; hits stay per rocket, volleys = ceil(hits / 3)
    answer = ask("how many bastard to kill a lampades")
    rockets = hits(answer)
    assert f"White Arrow ({math.ceil(rockets / 3)} volleys of 3) to kill" in answer
    assert "volley" not in ask("how many 68mm to kill a lampades")  # single-shot weapons unchanged
    assert re.search(r"White Arrow \(\d+( to \d+)? volleys? of 3\) to disable", ask("how many bastard to disable a hatchet"))
    assert calculator.volley_note({"Projectiles Per Shot": "3"}, "14 to 15") == " (5 volleys of 3)"
    assert calculator.volley_note({"Projectiles Per Shot": "3"}, "7 (Tier 1) 10 (Tier 2) 13 (Tier 3)") \
        == " (3 (Tier 1) 4 (Tier 2) 5 (Tier 3) volleys of 3)"
    assert calculator.volley_note({"Projectiles Per Shot": "3"}, 2) == " (1 volley of 3)"


# ------------------------------------------------------------------------- bunkers
BUNKER = dict(size=15, tier=3, green=-1, red=-1, rg=0, mg=2, atg=1, hg=1, shelter=0,
              obs=0, core=0, ic=0, sc=0, ws=0, fortress=0,
              **{"radar(small)": 0, "radar(large)": 0}, isg=0, wet=24)


def bunker(**changes):
    return calculator.command_bunker_kill_handler("satchel", dict(BUNKER, **changes))


def test_bunker_typed_question():
    answer = ask("how many tremola to kill a size 15 t3 bunker with 2 mg 3 atg 3 howi 1 ramp")
    assert answer.startswith("It takes") and "tier 3, 15 pieces" in answer and "bmat repair cost" in answer


def test_bunker_behaves_sensibly():
    assert hits(bunker(wet=0)) < hits(bunker(wet=24))  # freshly upgraded concrete is weaker
    assert hits(bunker(size=6, mg=0, atg=0, hg=0)) < hits(bunker(size=15, mg=0, atg=0, hg=0))  # bigger = tougher


@pytest.mark.parametrize("phrase, small, large", [
    ("1 radar", 0, 1),                  # unspecified radar = large
    ("2 radars", 0, 2),
    ("1 large radar", 0, 1),
    ("1 small radar", 1, 0),
    ("2 small radars", 2, 0),
    ("1 radar gari", 1, 0),
    ("3 radar garrisons", 3, 0),
    ("1 radar(small) 1 radar(large)", 1, 1),
])
def test_bunker_spec_radar_names(phrase, small, large):
    spec = parse.get_bunker_spec(f"size 10 t3 bunker with {phrase}")
    assert (spec["radar(small)"], spec["radar(large)"]) == (small, large)


def test_small_radar_bunker_is_counted():
    # it replaces a blank piece and has SI 0.9, so the bunker gets weaker, not stronger
    with_radar = bunker(**{"radar(small)": 1})
    assert "1 radar(small)" in with_radar
    assert hits(with_radar) < hits(bunker())
    assert "radar(small)" in bunker(tier=1, **{"radar(small)": 1})  # unlike the large radar, it exists at T1


def test_isg_garrison_bunker_piece():
    spec = parse.get_bunker_spec("size 10 t2 bunker with 2 isg 1 overwatch 1 mg")
    assert spec["isg"] == 3
    with_isg = bunker(isg=1)
    assert "1 isg" in with_isg and hits(with_isg) != hits(bunker())


def test_piece_at_a_tier_it_does_not_exist_at_is_rejected():
    typed = ask("how many satchels to kill a size 10 t2 bunker with 1 radar 2 mg")
    assert typed.startswith("Invalid bunker specification") and "`radar(large)` only exists at T3" in typed
    slash = bot.handle_bunker_kill_command("satchel", 10, 1, -1, -1, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 24)
    assert slash.startswith("Invalid bunker specification") and "`ic` only exists at T3" in slash
    # every piece is fine at T3, and the small radar exists at every tier
    assert ask("how many satchels to kill a size 10 t1 bunker with 1 small radar").startswith("It takes")


def test_bad_bunker_spec_explains_the_format():
    assert ask("how many satchels to kill size 3 bunker").startswith("Invalid bunker specification")


@pytest.mark.parametrize("tier_text", ["tier 3", "tier3", "Tier 3", "t3", "concrete"])
def test_bunker_spec_accepts_the_format_its_error_message_advertises(tier_text):
    answer = ask(f"how many satchels to kill size 15 {tier_text} bunker with 2 mg")
    assert answer == ask("how many satchels to kill size 15 t3 bunker with 2 mg")
    assert answer.startswith("It takes") and "tier 3, 15 pieces" in answer


def test_bunker_tier_digit_is_not_read_as_a_mod_count():
    # without "with", the words after "size" are scanned for "<count> <mod>"; "tier 2 ramp" is not 2 ramps
    assert parse.get_bunker_spec("size 10 tier 2 ramp")["ramp"] == 1


# --------------------------------------------------------------------------- errors
def test_bad_input_gets_friendly_replies():
    assert "target is not found" in ask("how many 40mm to kill zzzqqq")
    assert "weapon is not found" in ask("how many zzzqqq to kill silverhand")
    assert "not found in my data set" in ask("how many 40mm to disable trench")  # not a vehicle
    assert "not found in my data set" in ask("how many 40mm to dehusk silverhand")  # not a husk
    assert ask("what's the weather like?") is None  # normal chat is ignored


# ------------------------------------------------------------------------ /statsheet
@pytest.mark.parametrize(
    "kind, length",
    [("Structures", 7), ("Vehicles", 11), ("Emplacements", 11), ("Tripods", 11),
     ("Aircraft_Parts", 11), ("Multitier_structures", 5)],
)
def test_statsheet_layout_per_entity_type(kind, length):
    key = next(k for k, v in parse.targets.items() if v["ObjectType"] == kind)
    result = calculator.statsheet_handler(key)
    assert result[0] == kind and len(result) == length and result[2] == parse.targets[key]["Health"]
    weapon = calculator.statsheet_handler("75mm")
    assert weapon[0] == "Weapons" and weapon[2] == parse.weapons[parse.weapons_dictionary["75mm"]]["Damage"]


def test_statsheet_works_for_every_entity_and_rejects_unknown_names():
    failures = []
    for key in parse.all:
        try:
            result = calculator.statsheet_handler(key)
        except Exception as exc:  # noqa: BLE001
            failures.append(f"{key}: raised {exc!r}")
        else:
            if not isinstance(result, tuple):
                failures.append(f"{key}: returned {result!r}")
    assert not failures, failures[:5]
    with pytest.raises(bot.EntityNotFoundError):
        calculator.statsheet_handler("zzzqqqxxx")


# ----------------------------------------------------------------------- data checks
def test_aircraft_parts_come_last_so_fuzzy_ties_prefer_whole_targets():
    types = [v["ObjectType"] for v in parse.targets.values()]
    first_part = types.index("Aircraft_Parts")
    assert all(t == "Aircraft_Parts" for t in types[first_part:])


def test_update_script_folds_platforms_that_hit_like_their_base_ammo():
    sys.path.insert(0, str(ROOT / "scripts"))
    import update_data

    def weapon(name, damage="100", **fields):
        return {"Name": name, "Dev Name": fields.pop("dev", "T"), "Damage": damage, "DamageType": "HE", **fields}

    weapons = {
        "Torpedo": weapon("Torpedo", **{"Additional Names": "torp"}),
        "Sub Torpedo": weapon("Sub Torpedo", **{"Mount Dev Name": "SubGun", "Additional Names": "sub;TORP"}),
        "Plane Torpedo (-30% LV)": weapon("Plane Torpedo (-30% LV)", "70", **{"Mount Dev Name": "PlaneGun"}),
        "Volley Torpedo": weapon("Volley Torpedo", **{"Mount Dev Name": "VGun", "Projectiles Per Shot": "3"}),
        "Rocket": weapon("Rocket", dev="R", **{"Infantry Weapon Dev Name": "RL"}),  # no base entry
    }
    overrides = {k: {f: v for f, v in w.items() if f != "Damage"} for k, w in weapons.items()}

    folds = update_data.fold_platforms(weapons, overrides)

    assert folds == {"Sub Torpedo": "Torpedo"}
    assert list(weapons) == ["Torpedo", "Plane Torpedo (-30% LV)", "Volley Torpedo", "Rocket"]
    assert weapons["Torpedo"]["Additional Names"] == "torp;Sub Torpedo;sub"  # "TORP" is already there


def test_game_data_is_internally_consistent():
    """Cheap tripwire for a bad data update."""
    columns = {c for row in parse.damages.values() for c in row} - {"Name", "-", "ObjectType"}
    problems = []
    problems += [f"weapon {k}: unknown DamageType" for k, v in parse.weapons.items() if v["DamageType"] not in parse.damages]
    problems += [f"weapon {k}: Damage not numeric" for k, v in parse.weapons.items() if not is_number(v["Damage"])]
    problems += [f"weapon {k}: Projectiles Per Shot not numeric" for k, v in parse.weapons.items()
                 if "Projectiles Per Shot" in v and not is_number(v["Projectiles Per Shot"])]
    problems += [f"target {k}: Health not numeric" for k, v in parse.targets.items() if not is_number(v.get("Health"))]
    problems += [f"target {k}: unknown Mitigation Type" for k, v in parse.targets.items()
                 if v["ObjectType"] != "Multitier_structures" and v.get("Mitigation Type") not in columns]
    problems += [f"damage {k}.{c}: not numeric" for k, row in parse.damages.items() for c in columns
                 if c in row and not is_number(row[c])]
    problems += [f"alias {a}: points at missing target {k}" for a, k in parse.targets_dictionary.items() if k not in parse.targets]
    problems += [f"alias {a}: points at missing weapon {k}" for a, k in parse.weapons_dictionary.items() if k not in parse.weapons]
    problems += [f"bunker piece {k}: needs 3 tiers" for k, v in parse.bunker_stats.items()
                 if any(len(v[f]) != 3 for f in ("health", "si", "repair"))]
    assert not problems, problems[:10]