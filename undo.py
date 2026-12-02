"""Undo: put a Project back as it was, once, from a status line's Undo button."""

from collections.abc import Callable

from flask import Flask, redirect, render_template, request
from t6.verbs import Done

from forms import notice, redeem_undo, set_status, sub_key
from gateway import Gateway, Queued, describe


def register_undo(app: Flask, gateway: Gateway, csrf: Callable[[], str]) -> None:
    @app.post("/undo")
    def undo():
        """Put back what a status line's Undo button names, once: the correcting `movement correct`, nothing else."""
        redeemed = redeem_undo(request.form.get("token", ""))
        if isinstance(redeemed, str):
            return notice(redeemed, "/", "Today"), 400
        nonce, pairs = redeemed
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
        set_status("Undone. The Project is back as it was.")
        return redirect("/#fix", code=303)
