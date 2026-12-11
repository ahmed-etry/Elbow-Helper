"""Which battle-log modes are ranked battles."""

# Compared upper-cased: Clash sends these as ranked and legend.
RANKED_MODES = frozenset({"RANKED", "LEGEND"})


def battle_mode(battle: dict) -> str:
    return str(battle.get("battleType", "")).upper()
