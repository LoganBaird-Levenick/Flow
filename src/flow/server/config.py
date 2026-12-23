"""Settings: environment variables for the deployment, a JSON file for what the UI changes."""

from __future__ import annotations

import hmac
import json
import os
import secrets
import uuid
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .cipher import Cipher
from .models import PROVIDERS, ModelConfig
from .problems import Problem

KEY_VARIABLES = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY"}
CLAUDE_DEFAULT = "claude-opus-5-6"
# What settings.json holds, besides the models.
KEPT = (
    "active", "address", "alerts", "checks", "daily", "fresh", "keep_days", "language", "limits",
    "mailbox", "manager", "results", "roles", "safety", "search", "telegram", "voice",
)  # fmt: skip
ROLES = ("helpers", "fallback", "checks")


@dataclass
class Settings:
    data_dir: Path
    control_dir: Path
    host: str = "127.0.0.1"
    port: int = 7860
    max_steps: int = 150
    models: list[ModelConfig] = field(default_factory=list)
    active: str = ""
    address: str = ""  # where other devices open Flow, for example https://my-pc.tail1234.ts.net
    alerts: dict[str, Any] = field(default_factory=dict)  # see alerts.py
    checks: dict[str, Any] = field(default_factory=dict)  # results of model checks, by model
    fresh: dict[str, float] = field(default_factory=dict)  # when the extension last sent a session
    keep_days: int = 0  # finished tasks are deleted after this time. 0: never
    language: str = ""  # of the pages, for messages; see languages.py
    limits: dict[str, float] = field(default_factory=dict)  # see costs.py
    results: dict[str, Any] = field(default_factory=dict)  # final_check, offers: see finish.py
    daily: dict[str, Any] = field(default_factory=dict)  # when to send the page of the day
    roles: dict[str, str] = field(default_factory=dict)  # which model does what, see role()
    safety: dict[str, Any] = field(default_factory=dict)  # see safety.py
    search: dict[str, Any] = field(default_factory=dict)  # kind, url, api_key; see search.py
    mailbox: dict[str, Any] = field(default_factory=dict)  # see mailbox.py
    manager: dict[str, Any] = field(default_factory=dict)  # see managers.py
    telegram: dict[str, Any] = field(default_factory=dict)  # see telegram.py
    voice: dict[str, str] = field(default_factory=dict)  # model, language; see voice.py
    public_port: int = 7860  # where the user reaches it

    @property
    def file(self) -> Path:
        return self.data_dir / "settings.json"

    @classmethod
    def load(cls) -> Settings:
        env = os.environ
        settings = cls(
            data_dir=Path(env.get("FLOW_DATA_DIR", "data")).resolve(),
            control_dir=Path(env.get("FLOW_CONTROL_DIR", "/run/flow/control")),
            host=env.get("FLOW_HOST", "127.0.0.1"),
            port=int(env.get("FLOW_PORT", "7860")),
            max_steps=int(env.get("FLOW_MAX_STEPS") or 150),
            public_port=int(env.get("FLOW_PUBLIC_PORT") or env.get("FLOW_PORT") or 7860),
        )
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        if settings.file.exists():
            data = json.loads(settings.file.read_text())
            settings.take(settings.cipher.unseal(data))
            if settings.cipher.exposed(data):
                settings.save()
        settings._add_from_environment()
        return settings

    @property
    def cipher(self) -> Cipher:
        return Cipher(self.data_dir)

    def take(self, data: dict[str, Any]) -> None:
        """Use what export() returned."""
        known = {f.name for f in fields(ModelConfig)}
        if "models" in data:
            self.models = [
                ModelConfig(**{k: v for k, v in entry.items() if k in known})
                for entry in data["models"]
            ]
        for name in KEPT:
            if name in data:
                setattr(self, name, data[name])
        self.address = self.address or self.alerts.pop("address", "")  # where it used to be

    def set_address(self, text: str) -> None:
        """Where other devices open Flow. Empty: nowhere, only this computer does."""
        text = text.strip()
        parts = urlsplit(text if "://" in text or not text else f"https://{text}")
        if text and (parts.scheme not in ("http", "https") or not parts.hostname):
            raise Problem("Enter an address like https://my-pc.tail1234.ts.net.")
        self.address = f"{parts.scheme}://{parts.netloc}" if text else ""
        self.save()

    def export(self) -> dict[str, Any]:
        """Everything that is set here, with the secrets in plain text."""
        return {"models": [asdict(m) for m in self.models], **{n: getattr(self, n) for n in KEPT}}

    def _add_from_environment(self) -> None:
        """A model given in the environment always exists and wins over a saved copy of it."""
        env = os.environ
        found: ModelConfig | None = None
        if env.get("FLOW_MODEL"):
            context = env.get("FLOW_CONTEXT_WINDOW")
            vision = env.get("FLOW_VISION", "").lower()
            found = ModelConfig(
                id="environment",
                provider=env.get("FLOW_PROVIDER") or "ollama",
                model=env["FLOW_MODEL"],
                base_url=env.get("FLOW_BASE_URL", ""),
                api_key=env.get("FLOW_API_KEY", ""),
                context_window=int(context) if context else None,
                vision=None if not vision else vision in ("1", "true", "yes"),
            )
        elif env.get("ANTHROPIC_API_KEY"):
            found = ModelConfig("environment", "anthropic", CLAUDE_DEFAULT, "Claude")
        self.models = [m for m in self.models if m.id != "environment"]
        if found:
            self.models.insert(0, found)
        if self.active not in {m.id for m in self.models}:
            self.active = self.models[0].id if self.models else ""

    def save(self) -> None:
        partial = self.file.with_suffix(".part")
        partial.touch(mode=0o600)
        partial.write_text(json.dumps(self.cipher.seal(self.export()), indent=2))
        partial.replace(self.file)

    @property
    def model(self) -> ModelConfig | None:
        """The model in use, with its key filled in from the environment if it has none."""
        return self.model_for("")

    def model_for(self, id: str) -> ModelConfig | None:
        """A certain model, or the one in use if there is no such model any more."""
        wanted = {m.id: m for m in self.models}
        config = wanted.get(id) or wanted.get(self.active)
        return self.with_key(config) if config else None

    def role(self, name: str) -> ModelConfig | None:
        """The model for a certain part of the work, if the user has chosen one.

        "helpers" do parts of a task, "checks" look at steps and answers, and "fallback" takes
        over when the first model fails.
        """
        found = next((m for m in self.models if m.id == self.roles.get(name)), None)
        return self.with_key(found) if found else None

    def set_roles(self, values: dict[str, Any]) -> None:
        known = {m.id for m in self.models}
        for name in ROLES:
            if name in values:
                id = str(values[name] or "")
                if id and id not in known:
                    raise Problem("There is no such model.")
                self.roles[name] = id
        self.save()

    @staticmethod
    def with_key(config: ModelConfig) -> ModelConfig:
        # Only for the provider's own endpoint: a key must not travel to some other server.
        if config.api_key or config.base_url:
            return config
        return replace(config, api_key=os.environ.get(KEY_VARIABLES.get(config.provider, ""), ""))

    def put_model(self, data: dict[str, Any]) -> ModelConfig:
        """Add a model or change one. A missing api_key keeps the stored one."""
        current = next((m for m in self.models if m.id == data.get("id")), None)
        provider = str(data.get("provider", ""))
        name = str(data.get("model", "")).strip()
        if provider not in PROVIDERS:
            raise ValueError("Choose a provider.")
        if not name:
            raise ValueError("Choose a model.")
        base_url = str(data.get("base_url") or "").strip()
        if base_url and not base_url.startswith(("http://", "https://")):
            raise ValueError("The base URL must start with http:// or https://.")
        key = data.get("api_key")
        if key is None and current and current.base_url == base_url:
            key = current.api_key
        known = ("native", "text", "clicks")
        tools = data.get("tools") if data.get("tools") in known else "auto"
        config = ModelConfig(
            id=current.id if current else uuid.uuid4().hex[:12],
            provider=provider,
            model=name,
            name=str(data.get("name") or "").strip(),
            base_url=base_url,
            api_key=str(key or "").strip(),
            context_window=int(data["context_window"]) if data.get("context_window") else None,
            vision=data.get("vision") if isinstance(data.get("vision"), bool) else None,
            tools=tools,
            effort=str(data.get("effort") or "").strip(),
            temperature=_number(data.get("temperature")),
            price_input=_number(data.get("price_input")),
            price_output=_number(data.get("price_output")),
            price_cached=_number(data.get("price_cached")),
        )
        if current:
            self.models[self.models.index(current)] = config
            if (current.model, current.base_url) != (name, base_url):
                self.checks.pop(current.id, None)
        else:
            self.models.append(config)
        self.active = self.active or config.id
        self.save()
        return config

    def remove_model(self, id: str) -> None:
        self.models = [m for m in self.models if m.id != id]
        self.checks.pop(id, None)
        self.roles = {name: used for name, used in self.roles.items() if used != id}
        if self.active == id:
            self.active = self.models[0].id if self.models else ""
        self.save()

    def public(self) -> dict[str, Any]:
        """For the UI. Keys never leave the server."""
        models = []
        for config in self.models:
            data = asdict(config)
            data["has_key"] = bool(self.with_key(config).api_key)
            del data["api_key"]
            data["label"] = config.label
            data["check"] = self.checks.get(config.id)
            models.append(data)
        roles = {name: self.roles.get(name, "") for name in ROLES}
        limits = {name: self.limits.get(name, 0) for name in ("task", "month")}
        return {
            "active": self.active, "models": models, "roles": roles, "limits": limits,
            "final_check": self.results.get("final_check", True),
            "offers": self.results.get("offers", True),
            "film": self.results.get("film", True), "language": self.language or "en",
        }  # fmt: skip

    def token(self) -> str:
        """The secret that opens the UI. Made once, unless FLOW_TOKEN sets it."""
        return os.environ.get("FLOW_TOKEN") or self._made_token()

    def _made_token(self) -> str:
        path = self.data_dir / "token"
        if not path.exists():
            path.touch(mode=0o600)
            path.write_text(secrets.token_urlsafe(24))
        return path.read_text().strip()

    def token_for(self, purpose: str) -> str:
        """A token that is good for one thing only, for programs that need no more."""
        return hmac.new(self.token().encode(), purpose.encode(), "sha256").hexdigest()[:40]


class MemberSettings(Settings):
    """Of somebody after the first person. What is about the computer is as the first one set it."""

    SHARED = ("models", "roles", "checks", "limits", "address", "search")

    def __init__(self, first: Settings, folder: Path) -> None:
        self.first = first
        super().__init__(
            folder, first.control_dir, first.host, first.port, first.max_steps,
            public_port=first.public_port,
        )  # fmt: skip

    @classmethod
    def open(cls, first: Settings, folder: Path) -> MemberSettings:
        settings = cls(first, folder)
        folder.mkdir(parents=True, exist_ok=True)
        if settings.file.exists():
            settings.take(settings.cipher.unseal(json.loads(settings.file.read_text())))
        return settings

    @property  # type: ignore[override]
    def active(self) -> str:
        """Their own choice among the models, if they have made one."""
        known = {model.id for model in self.models}
        return self._active if self._active in known else self.first.active

    @active.setter
    def active(self, id: str) -> None:
        self._active = id

    def export(self) -> dict[str, Any]:
        own = {name: getattr(self, name) for name in KEPT if name not in self.SHARED}
        return {**own, "active": self._active}

    def token(self) -> str:
        """FLOW_TOKEN is the first person's."""
        return self._made_token()


def _shared(name: str) -> property:
    return property(lambda self: getattr(self.first, name), lambda self, value: None)


for _name in MemberSettings.SHARED:
    setattr(MemberSettings, _name, _shared(_name))


def _number(value: Any) -> float | None:
    return None if value in (None, "") else float(value)
