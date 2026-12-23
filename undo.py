"""Undo: take back a Project fix or an Inbox choice, once, from a status line's Undo button."""

from collections.abc import Callable

from flask import Flask, redirect, render_template, request
from t6.verbs import Done

from forms import notice, redeem_undo, set_status, sub_key
from gateway import Gateway, Queued, describe


def register_undo(app: Flask, gateway: Gateway, csrf: Callable[[], str]) -> None:
    @app.post("/undo")
    def undo():
        """Put back what a status line's Undo button names, once.

        A Project fix is a correcting `movement correct`; an Inbox choice is `drive approve undo`.
        """
        redeemed = redeem_undo(request.form.get("token", ""))
        if isinstance(redeemed, str):
            return notice(redeemed, "/", "Today"), 400
        nonce, pairs, approval = redeemed
        if approval:
            capture, item = approval
            outcomes = [
                gateway.submit(
                    "drive_approve_undo",
                    {"capture": capture, "item": item},
                    sub_key(nonce, capture),
                )
            ]
            said = "Undone. The item is waiting to be approved again."
            back = f"/#item-approve-{capture}-{item}"
        else:
            said, back = "Undone. The Project is back as it was.", "/#fix"
            outcomes = [
                gateway.submit(
                    "movement_correct",
                    {"movement": movement, "project": before},
                    sub_key(nonce, movement),
                )
                for movement, before in pairs
            ]
        refused = [describe(o) for o in outcomes if not isinstance(o, (Done, Queued))]
        if refused:
            return notice("Not undone: " + " ".join(refused), "/", "Today"), 409
        if any(isinstance(o, Queued) for o in outcomes):
            return render_template("queued.html"), 202
        set_status(said)
        return redirect(back, code=303)
