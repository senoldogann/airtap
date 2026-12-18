"""Keep recognized account entry controls in the observation, never choose or click one."""

from __future__ import annotations

from airtap.models import AXNode

# A method contributes at most one control. Compare titles only, never field values or page prose.
_METHODS = {
    label: method
    for method, labels in {
        "google": ("Continue with Google", "Sign in with Google", "Sign up with Google", "Google ile devam et", "Jatka Googlella"),
        "email": ("Sign up with email", "Register with email", "E-posta ile kaydol", "Rekisteröidy sähköpostilla"),
        "register": ("Sign up", "Register", "Create account", "Create an account", "Hesap oluştur", "Kaydol", "Luo tili"),
    }.items()
    for label in (text.casefold() for text in labels)
}
_IDENTITY_FIELDS = frozenset({"email or username", "username or email", "email address or username", "kullanıcı adı veya e-posta"})


def visible_account_routes(elements: list[AXNode]) -> list[int]:
    """Indices, in screen order. A login form must be visible; a footer link alone is not a login wall."""
    form = False
    routes: dict[str, int] = {}
    for index, node in enumerate(elements):
        if node.source != "ax" or not node.enabled or node.w <= 0 or node.h <= 0:
            continue
        if node.role == "AXSecureTextField":
            form = True
        elif node.role == "AXTextField":
            form |= " ".join(node.title.split()).casefold() in _IDENTITY_FIELDS
        elif node.role in ("AXButton", "AXLink"):
            method = _METHODS.get(" ".join(node.title.split()).casefold())
            if method is not None:
                routes.setdefault(method, index)
    return list(routes.values()) if form else []
