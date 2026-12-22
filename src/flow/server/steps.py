"""What agents and routines do alike: run code, sign in, and have the user decide on clicks."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from .sandbox import CellResult, Sandbox
from .sessions import Session
from .vault import Entry, Vault, VaultError, host_of, under

if TYPE_CHECKING:
    from .routines import Routines

OUTCOMES = {
    "signed_in": "You are signed in to {site} as {user}.",
    "already": "Somebody is signed in to {site} already, so there was no form. Look at the page to "
    "see whether it is the right account.",
    "needs_code": "{site} asks for a verification code. Call ask_user, so that the user can enter "
    "it in the browser window.",
    "rejected": "{site} did not accept the saved login for {user}. Do not try it again: the "
    "account could be locked. Tell the user.",
    "elsewhere": "The form is on {detail}, and the saved login is for {site} only, so it was not "
    "used. Call ask_user and let the user sign in, in the browser window.",
    "no_form": "There was no form to sign in on {url}. Open the page that has it, then call "
    "sign_in again, or call ask_user and let the user sign in.",
    "failed": "Signing in did not work: {detail} Call ask_user and let the user sign in, in the "
    "browser window.",
}


class Steps:
    def __init__(
        self, session: Session, sandbox: Sandbox, vault: Vault, routines: Routines, limit: int
    ) -> None:
        self.session = session
        self.sandbox = sandbox
        self.vault = vault
        self.routines = routines
        self.limit = limit

    # -- code -----------------------------------------------------------------------------

    async def execute(
        self, code: str, *, timeout: float = 120, observe: bool = True,
        on_output: Callable[[str], Awaitable[None]] | None = None, guard: bool = False,
    ) -> CellResult:  # fmt: skip
        """Run code. With `guard`, important clicks are held back, if the user wants that."""
        return await self.sandbox.execute(
            self.session.id, code, browser=self.session.browser, timeout=timeout,
            limit=self.limit, observe=observe, on_output=on_output or self.show_output,
            guard=guard and self.session.approve != "never",
        )  # fmt: skip

    async def show_output(self, text: str) -> None:
        self.session.stream("output", text)

    def show_result(self, id: str, result: CellResult) -> list[tuple[object, str]]:
        """Record what a cell did. Returns its images, for the history."""
        images = [self.session.save_image(mime, data) for mime, data in result.images]
        self.session.emit(
            "result", id=id, status=result.status, output=result.output, state=result.state,
            images=[name for _, name in images], duration=result.duration,
        )  # fmt: skip
        return images

    # -- decisions ------------------------------------------------------------------------

    async def settle_held(self, result: CellResult) -> list[str]:
        """Have the user decide on clicks that were held back. Returns notes for the model."""
        session, notes = self.session, []
        for item in result.held:
            session.emit("hold", **item)
            decision = await session.wait_for_user("hold", item["id"])
            allowed, said = bool(decision.get("approved")), str(decision.get("text") or "").strip()
            done = await self.sandbox.decide(session.browser, item["id"], allowed)
            session.emit("decision", id=item["id"], approved=allowed, text=said, done=done)
            name = f"The click on “{item['label']}” was held back for the user to decide."
            if not allowed:
                notes.append(
                    f"{name} They did not allow it, so nothing was sent."
                    + (f" They said: {said}" if said else " Do not try it another way.")
                )
            elif done:
                notes.append(f"{name} They allowed it, and it has been carried out now.")
            else:
                notes.append(f"{name} They allowed it, but the page has changed. Do it again.")
        if notes:
            await self.sandbox.execute(
                session.id, "wait(1)", browser=session.browser, observe=False, limit=1000
            )
        return notes

    # -- logins ---------------------------------------------------------------------------

    def usable_logins(self) -> list[Entry]:
        """The saved logins this task may use."""
        session = self.session
        if not session.logins:
            return []
        return [
            entry for entry in self.vault.entries.values()
            if not session.sites or any(
                under(entry.site, site) or under(site, entry.site) for site in session.sites
            )
        ]  # fmt: skip

    async def sign_in(self, id: str, site: str, account: str) -> tuple[bool, str]:
        """Use a saved login. The model learns whether it worked, and nothing else."""
        usable = {entry.id for entry in self.usable_logins()}
        found = [entry for entry in self.vault.find(site) if entry.id in usable]
        if account:
            found = [e for e in found if e.username.lower() == account.lower()] or found
        host = host_of(site) or site
        if not found:
            return False, (
                f"There is no saved login for {host} that this task may use. Call ask_user and "
                "let the user sign in, in the browser window."
            )
        if len(found) > 1:
            names = ", ".join(repr(entry.username) for entry in found[:20])
            return False, f"There are several logins for {host}. Give one as `account`: {names}."
        entry = found[0]
        self.session.emit("sign_in", id=id, site=entry.site, account=entry.username)
        try:
            result = await self.sandbox.sign_in(self.session.browser, self.vault.reveal(entry))
        except VaultError as error:
            result = {"status": "failed", "url": "", "detail": str(error)}
        self.session.emit("signed_in", id=id, status=result["status"], detail=result["detail"])
        ok = result["status"] in ("signed_in", "already")
        if ok:
            self.routines.note_sign_in(self.session, entry.site)
        text = OUTCOMES.get(result["status"], OUTCOMES["failed"]).format(
            site=entry.site, user=entry.username or "the user", url=result["url"],
            detail=result["detail"],
        )  # fmt: skip
        return ok, text
