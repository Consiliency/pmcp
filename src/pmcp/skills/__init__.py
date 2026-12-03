"""Content-only Skills over MCP (``specs/mcp-skills.md``).

``pmcp.skills.upstream`` holds the S0 first-party package: the packaged,
digest-pinned manifest, its exact-byte verifier and the upstream route the
gateway registers when the operator enables it. Nothing here runs unless the
operator sets ``PMCP_SKILLS_FIRST_PARTY=1`` with the manifest pin.
"""
