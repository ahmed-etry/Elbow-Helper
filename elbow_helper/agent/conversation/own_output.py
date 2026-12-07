"""What the bot's own confirmed changes and closed Confirm cards look like when they come back to the model."""

CARD_ENDS = {"cancelled": "was cancelled", "expired": "expired",
             "replaced": "was replaced by a newer card", "unqueued": "couldn't start"}


def action_outcome(data):
    """The outcome a turn records, a run after Confirm or a card that closed without running, or None."""
    if not isinstance(data, dict):
        return None
    if "action_run_id" in data:
        return {"ran_after_confirm": data.get("status"), "changes": [
            {"label": action.get("label"), "status": action.get("status"),
             **({"reason": action["reason"]} if action.get("reason") else {}),
             **({"links": list(action["target_links"])} if action.get("target_links") else {})}
            for action in data.get("actions", ())]}
    if data.get("confirmation") in CARD_ENDS:
        return {"confirm_card": CARD_ENDS[data["confirmation"]], "nothing_ran": True,
                "changes": list(data.get("actions", ()))}
    return None
