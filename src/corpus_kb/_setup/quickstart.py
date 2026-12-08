"""The ``corpus-kb quickstart`` step machine (novice first-run path).

Idempotent steps take a fresh clone to a first successful search. The
runner below owns the shared spine: preflight Ollama, models, doctor,
and the honest exit rule. The storage route lives beside it —
``quickstart_postgres`` (DSN resolution, schema, write-back) and
``quickstart_duckdb`` (the shared ``setup --backend duckdb``
pipeline). ``quickstart_types.choose_backend`` makes the choice.

All network and subprocess work lives behind the :class:`QuickstartDeps`
callables, so tests run the machine with fakes only. Config problems
(missing DSN, unparsable DSN, ambiguous write target) raise ValueError —
the CLI maps that to exit code 3. Shared dataclasses, states, and
config readers live in ``quickstart_types``.
"""

from __future__ import annotations

import os

from corpus_kb._setup.quickstart_types import (
    STATE_FAIL,
    STATE_FIX,
    STATE_OK,
    QuickstartDeps,
    QuickstartOptions,
    QuickstartOutcome,
    StepResult,
    cfg_dict,
    cfg_str,
    model_present,
    reranker_note,
    runtime_dsn,
)


class QuickstartRunner:
    """Runs the six steps against injected collaborators."""

    def __init__(self, opts: QuickstartOptions, deps: QuickstartDeps) -> None:
        self._opts = opts
        self._deps = deps
        self.outcome = QuickstartOutcome()
        self._resolved_dsn: str | None = None
        self._adopted: str | None = None
        self._adopted_backend = "postgres"
        # Provisioning takes --superuser-dsn, or CORPUS_KB_SUPERUSER_DSN when
        # the flag is absent (issue #364); the flag wins, empty env is absent.
        self._superuser_dsn = (
            opts.superuser_dsn or os.environ.get("CORPUS_KB_SUPERUSER_DSN") or None
        )

    @property
    def _configured(self) -> str:
        """The configured DSN, resolved lazily (the duckdb route skips it)."""
        if self._resolved_dsn is None:
            self._resolved_dsn = runtime_dsn(self._deps.config)
        return self._resolved_dsn

    async def run(self) -> int:
        """Run every step; return 0 when nothing failed, else 1."""
        if self._opts.backend == "duckdb":
            from corpus_kb._setup.quickstart_duckdb import run_duckdb_branch

            await run_duckdb_branch(self)
            return self.outcome.exit_code
        from corpus_kb._setup.quickstart_postgres import run_postgres_branch

        await run_postgres_branch(self)
        await self._step_models()
        await self._step_doctor()
        failed = any(step.state == STATE_FAIL and step.gates_exit for step in self.outcome.steps)
        self.outcome.exit_code = 1 if failed else 0
        return self.outcome.exit_code

    def _add(
        self,
        name: str,
        state: str,
        detail: str,
        extra: tuple[str, ...] = (),
        *,
        gates_exit: bool = True,
    ) -> None:
        self.outcome.steps.append(StepResult(name, state, detail, extra, gates_exit))

    async def _preflight_ollama(self) -> None:
        """The Ollama reachability line (both routes; never gates the exit)."""
        base_url = cfg_str(cfg_dict(self._deps.config, "embedding"), "base_url")
        status, version = await self._ollama_version(base_url)
        if status is None:
            self._add(
                "preflight-ollama",
                STATE_FAIL,
                f"Ollama unreachable at {base_url}. Start it with: ollama serve",
                gates_exit=False,
            )
        elif status != 200:
            self._add(
                "preflight-ollama",
                STATE_FAIL,
                f"Ollama answered HTTP {status}",
                gates_exit=False,
            )
        else:
            self._add("preflight-ollama", STATE_OK, f"Ollama version {version}", gates_exit=False)

    async def _step_models(self) -> None:
        base_url = cfg_str(cfg_dict(self._deps.config, "embedding"), "base_url")
        answer = await self._deps.ollama_get(base_url, "/api/tags")
        if answer is None or answer[0] != 200:
            detail = "Ollama did not answer /api/tags" if answer is None else f"HTTP {answer[0]}"
            # Law 3 (F2c): no tags answer, no pull. Name the fix instead.
            from corpus_kb.registry.capabilities.provisions import start_ollama_steps

            # Degrade, not a crash: lexical-only search serves, so the
            # models step reports FAIL but never gates the exit.
            self._add(
                "models",
                STATE_FAIL,
                f"{detail}; cannot check the models",
                start_ollama_steps(self._wanted_models()),
                gates_exit=False,
            )
            return
        listed = answer[1].get("models")
        present = {
            str(entry.get("name", ""))
            for entry in (listed if isinstance(listed, list) else [])
            if isinstance(entry, dict)
        }
        missing = [name for name in self._wanted_models() if not model_present(present, name)]
        note = reranker_note(cfg_str(cfg_dict(self._deps.config, "reranking"), "model"))
        if not missing:
            self._add("models", STATE_OK, "All configured models are present", note)
        elif not self._opts.pull_models:
            extra = tuple(f"ollama pull {name}" for name in missing) + note
            self._add("models", STATE_FIX, "Missing models; pull commands printed", extra)
        else:
            await self._pull_missing(missing, note)

    async def _pull_missing(self, missing: list[str], note: tuple[str, ...]) -> None:
        failed = [name for name in missing if self._deps.pull_model(name) != 0]
        if failed:
            extra = tuple(f"ollama pull {name}" for name in failed) + note
            self._add(
                "models",
                STATE_FAIL,
                f"Pull failed: {', '.join(failed)}",
                extra,
                gates_exit=False,
            )
            return
        self._add(
            "models",
            STATE_FIX,
            f"Pulled {len(missing)} models: {', '.join(missing)}",
            note,
        )

    def _wanted_models(self) -> list[str]:
        config = self._deps.config
        wanted = (
            cfg_str(cfg_dict(config, "embedding"), "model"),
            cfg_str(cfg_dict(config, "judge"), "model"),
            cfg_str(cfg_dict(cfg_dict(config, "retrieval"), "self_query"), "model"),
            cfg_str(cfg_dict(cfg_dict(config, "ingest"), "contextualize"), "model"),
        )
        seen: list[str] = []
        for name in wanted:
            if name and name not in seen:
                seen.append(name)
        return seen

    async def _step_doctor(self) -> None:
        adopted_config = dict(self._deps.config)
        if self._adopted is not None:
            adopted_config["database"] = {
                "backend": self._adopted_backend,
                "connection_string": self._adopted,
            }
            self._deps.set_env_dsn(self._adopted)
        code = await self._deps.run_doctor(adopted_config)
        state = STATE_OK if code == 0 else STATE_FAIL
        detail = "Doctor report above" if state == STATE_OK else "Doctor reported failures"
        self._add("doctor", state, detail)

    async def _ollama_version(self, base_url: str) -> tuple[int | None, str]:
        answer = await self._deps.ollama_get(base_url, "/api/version")
        if answer is None:
            return None, ""
        return answer[0], str(answer[1].get("version", "unknown"))
