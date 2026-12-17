"""Vault-aware semantic form filling that keeps secrets out of logs and return values."""

from __future__ import annotations

import inspect
import logging
import re
from collections.abc import Awaitable, Callable, Sequence
from typing import Literal

from pydantic import BaseModel, model_validator

from airtap.browser.workspace import BrowserWorkspace

logger = logging.getLogger(__name__)

REDACTED_PLACEHOLDER = "[REDACTED]"
_VAULT_REF_RE = re.compile(r"^vault://[a-zA-Z0-9_-]+/[a-zA-Z0-9._-]+$")


class VaultResolutionError(RuntimeError):
    """Raised when a ``vault://`` reference cannot be resolved into a browser sink."""


class FormFieldSpec(BaseModel):
    """Specification for a single form field filled via semantic locators."""

    label: str
    selector_hint: str | None = None
    vault_ref: str | None = None
    literal_value: str | None = None
    sensitive: bool = False

    @model_validator(mode="after")
    def _validate_value_source(self) -> FormFieldSpec:
        if self.vault_ref is not None and self.literal_value is not None:
            raise ValueError("Provide either vault_ref or literal_value, not both")
        if self.vault_ref is None and self.literal_value is None:
            raise ValueError("Either vault_ref or literal_value must be provided")
        if self.vault_ref is not None:
            if not _VAULT_REF_RE.match(self.vault_ref):
                raise ValueError(f"Invalid vault_ref '{self.vault_ref}'; expected format 'vault://<category>/<alias>'")
            self.sensitive = True
        return self


class FormFillFieldResult(BaseModel):
    """Audit-safe outcome for one filled form field (never contains raw secrets)."""

    label: str
    source: Literal["vault", "literal"]
    filled: bool
    redacted_value: str


class FormFillResult(BaseModel):
    """Audit-safe outcome for a completed form-filling operation."""

    tab_id: str
    domain: str
    fields: list[FormFillFieldResult]
    all_succeeded: bool


VaultSinkCallback = Callable[[str], Awaitable[None] | None]
ResolveForSinkFn = Callable[[str, str, VaultSinkCallback], Awaitable[None] | None]


class VaultAwareFormFiller:
    """Fills web forms using semantic locators while routing ``vault://`` secrets directly to browser sinks."""

    def __init__(
        self,
        workspace: BrowserWorkspace,
        resolve_for_sink: ResolveForSinkFn | None = None,
    ) -> None:
        self._workspace = workspace
        self._resolve_for_sink = resolve_for_sink

    async def fill_form(
        self,
        fields: Sequence[FormFieldSpec],
        *,
        tab_id: str | None = None,
    ) -> FormFillResult:
        """Fill all fields on the active or specified tab without leaking secrets into logs or results."""
        summary = await self._workspace.extract_page_summary(tab_id=tab_id)
        resolved_tab_id = summary.tab_id
        domain = summary.domain

        results: list[FormFillFieldResult] = []
        for field in fields:
            result = await self._fill_single_field(field, tab_id=resolved_tab_id, domain=domain)
            results.append(result)

        return FormFillResult(
            tab_id=resolved_tab_id,
            domain=domain,
            fields=results,
            all_succeeded=all(item.filled for item in results),
        )

    async def _fill_single_field(
        self,
        field: FormFieldSpec,
        *,
        tab_id: str,
        domain: str,
    ) -> FormFillFieldResult:
        if field.vault_ref is not None:
            await self._fill_from_vault(field, tab_id=tab_id, domain=domain)
            logger.info("Filled form field '%s' via vault_ref '%s' on domain '%s'", field.label, field.vault_ref, domain)
            return FormFillFieldResult(
                label=field.label,
                source="vault",
                filled=True,
                redacted_value=REDACTED_PLACEHOLDER,
            )

        assert field.literal_value is not None
        await self._workspace.fill_semantic(
            field.literal_value,
            tab_id=tab_id,
            label=field.label,
            selector_hint=field.selector_hint,
        )
        redacted = REDACTED_PLACEHOLDER if field.sensitive else field.literal_value
        logger.info("Filled form field '%s' on domain '%s' (sensitive=%s)", field.label, domain, field.sensitive)
        return FormFillFieldResult(
            label=field.label,
            source="literal",
            filled=True,
            redacted_value=redacted,
        )

    async def _fill_from_vault(
        self,
        field: FormFieldSpec,
        *,
        tab_id: str,
        domain: str,
    ) -> None:
        assert field.vault_ref is not None
        if self._resolve_for_sink is None:
            raise VaultResolutionError(f"No resolve_for_sink callback configured to resolve '{field.vault_ref}'")

        sink_invoked = False

        if inspect.iscoroutinefunction(self._resolve_for_sink):

            async def _async_sink(secret_value: str) -> None:
                nonlocal sink_invoked
                sink_invoked = True
                await self._workspace.fill_semantic(
                    secret_value,
                    tab_id=tab_id,
                    label=field.label,
                    selector_hint=field.selector_hint,
                )

            maybe_awaitable = self._resolve_for_sink(field.vault_ref, domain, _async_sink)
            if maybe_awaitable is not None:
                await maybe_awaitable
        else:
            ephemeral_holder: list[str] = []

            def _sync_sink(secret_value: str) -> None:
                nonlocal sink_invoked
                sink_invoked = True
                ephemeral_holder.append(secret_value)

            try:
                maybe_awaitable = self._resolve_for_sink(field.vault_ref, domain, _sync_sink)
                if maybe_awaitable is not None:
                    await maybe_awaitable
                if ephemeral_holder:
                    await self._workspace.fill_semantic(
                        ephemeral_holder[0],
                        tab_id=tab_id,
                        label=field.label,
                        selector_hint=field.selector_hint,
                    )
            finally:
                ephemeral_holder.clear()

        if not sink_invoked:
            raise VaultResolutionError(f"Vault resolver did not deliver a value to the sink for '{field.vault_ref}'")
