"""Settings: environment variables for the deployment, a JSON file for what the UI changes."""

from __future__ import annotations

import json
import os
import secrets
import uuid
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from typing import Any

from .models import PROVIDERS, ModelConfig

KEY_VARIABLES = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY"}
CLAUDE_DEFAULT = "claude-opus-5-6"


@dataclass
class Settings:
    data_dir: Path
    control_dir: Path
    host: str = "127.0.0.1"
    port: int = 7860
    max_steps: int = 150
    models: list[ModelConfig] = field(default_factory=list)
    active: str = ""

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
        )
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        if settings.file.exists():
            data = json.loads(settings.file.read_text())
            known = {f.name for f in fields(ModelConfig)}
            settings.models = [
                ModelConfig(**{k: v for k, v in entry.items() if k in known})
                for entry in data.get("models", [])
            ]
            settings.active = data.get("active", "")
        settings._add_from_environment()
        return settings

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
        data = {"active": self.active, "models": [asdict(m) for m in self.models]}
        partial = self.file.with_suffix(".part")
        partial.touch(mode=0o600)
        partial.write_text(json.dumps(data, indent=2))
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
        tools = data.get("tools") if data.get("tools") in ("native", "text") else "auto"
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
            temperature=float(data["temperature"])
            if data.get("temperature") not in (None, "")
            else None,
        )
        if current:
            self.models[self.models.index(current)] = config
        else:
            self.models.append(config)
        self.active = self.active or config.id
        self.save()
        return config

    def remove_model(self, id: str) -> None:
        self.models = [m for m in self.models if m.id != id]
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
            models.append(data)
        return {"active": self.active, "models": models}

    def token(self) -> str:
        """The secret that opens the UI. Made once, unless FLOW_TOKEN sets it."""
        if token := os.environ.get("FLOW_TOKEN"):
            return token
        path = self.data_dir / "token"
        if not path.exists():
            path.touch(mode=0o600)
            path.write_text(secrets.token_urlsafe(24))
        return path.read_text().strip()
