"""The install command for each SDK Provo uses, pinned to the version the tests run against.

Every "needs ...: pip install ..." message Provo prints comes from here. AP2's SDK is installed from its pinned
GitHub commit, since `ap2` on PyPI is an unrelated package. They match the package's dependency groups.
"""

PINS = {
    "x402": "==2.28.0",
    "pympp": "==0.22.0",
    "stripe": "==17.0.0",
    "lithic": "==0.135.0",
    "mcp": "==2.3.0",
    "ucp-sdk": "==0.5.0",
    "ap2": " @ git+https://github.com/google-agentic-commerce/AP2@e1ea56db72a6385bce3e5c1112b3a56ce60acb43",
}
INSTALL_HTTPX = 'pip install "httpx>=0.28"'  # not a payment SDK: any recent version


def pip(package: str, *extras: str) -> str:
    """Return the pip command that installs a package with extras, at its pinned version.

    For example, `pip("x402", "httpx", "evm")` is `pip install "x402[httpx,evm]==2.28.0"`.
    """
    name = f"{package}[{','.join(extras)}]" if extras else package
    return f'pip install "{name}{PINS[package]}"'
