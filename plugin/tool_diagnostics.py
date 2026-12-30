"""Optional, read-only Desktop budget diagnostics. No conversation, refresh or inference RPCs."""
import http.client
import json
from pathlib import Path

from . import dispatch_log
from .tool_loading import CORE, MODEL_TOOLS, MODES, _COSTS, parse, summary


def _costs(group, server):
    return {tool["name"]: tool.get("numTokens", 0) for g in group.get("groups", [])
            if g.get("type") == "TOKEN_TYPE_MCP_TOOLS" for s in g.get("children", [])
            if s.get("name") == server for tool in s.get("children", []) if tool["name"] in MODEL_TOOLS}


def analyze(local, states, budget):
    server = local["server"]
    matches = [s for s in states.get("states", []) if s["spec"].get("serverName") == server]
    if len(matches) != 1:
        return {"status": "registration_unknown"}
    state = matches[0]
    if state.get("status") != "MCP_SERVER_STATUS_READY" or any(state.get("toolErrors", [])):
        return {"status": "not_ready", "tool_errors": sum(bool(e) for e in state.get("toolErrors", []))}
    names = {t["name"] for t in state.get("tools", [])}
    if local["disabled"]:
        return {"status": "disabled", "disabled": local["disabled"]}
    if not names.issuperset(MODEL_TOOLS):
        return {"status": "missing_tools", "missing": sorted(set(MODEL_TOOLS)-names)}
    spec = state["spec"]
    if "toolConfig" not in spec:
        return {"status": "loading_unknown"}
    actual = summary(dict(tools=spec["toolConfig"], enabledTools=spec.get("enabledTools", []),
                          disabledTools=spec.get("disabledTools", [])))
    if actual["disabled"]:
        return {"status": "disabled", "disabled": actual["disabled"]}
    mismatch = set(actual["eager"]) != set(local["eager"])
    result = dict(loaded=not mismatch, loaded_eager=actual["eager"])
    if mismatch:
        result.update(status="reload_required", suggestion="check_cache_and_reload"
                      if len(actual["eager"]) == len(MODEL_TOOLS) else "reload")
    values = _costs(budget.get("customizationTokenBase", {}), server)
    if (set(values) != set(MODEL_TOOLS) or "truncatedCustomizationTokenBase" not in budget
            or not budget.get("customizationBudget")):
        result.setdefault("status", "budget_unknown")
        return result
    dropped = _costs(budget["truncatedCustomizationTokenBase"], server)
    remaining = budget.get("remainingBudget", 0)
    result.setdefault("status", "truncated" if dropped else "not_truncated")
    result.update(budget=budget["customizationBudget"], remaining=remaining, monitor_tokens=sum(values.values()),
                  dropped=sorted(dropped), truncated=bool(dropped))
    if dropped and not mismatch:
        # Use current host costs for unchanged tools, estimate only the changed ones.
        def savings(mode):
            return sum(values[n] - _COSTS[n][int(n not in MODES[mode])] for n in MODEL_TOOLS
                       if (n in local["eager"]) != (n in MODES[mode]))
        options = {key: remaining + savings(key) for key in MODES}
        result["estimated_remaining"] = options
        choices = ["lazy"] if set(CORE).issubset(dropped) else list(MODES)
        result["suggestion"] = next((m for m in choices if options[m] >= 0 and m != local["mode"]),
                                    "free_budget")
    return result


def check_host(target, local, workspace=None):
    """Bind only to one active hub in the same standard app profile. No remote hosts."""
    try:
        home = Path.home()
        root = home.resolve()/".gemini"
        expected = root/"config/plugins/antigravity-codex-monitor"
        if target != expected or expected.resolve() != expected or local["status"] != "config_only":
            return {"status": "profile_unknown"}
    except (OSError, RuntimeError):
        return {"status": "profile_unknown"}
    folder = root/"antigravity/daemon"
    if workspace and (not workspace.is_absolute() or not workspace.is_dir()):
        return {"status": "workspace_unknown"}
    try:
        hubs = []
        for path in folder.glob("hub_*.json"):
            try:
                if path.resolve() != path or path.stat().st_size > 65536:
                    continue
                meta = parse(path.read_bytes())
            except (OSError, RuntimeError, ValueError):
                # A stale or partially written record cannot identify a hub.
                continue
            pid = meta.get("pid")
            if (type(pid) is int and 0 < pid <= 2147483647 and path.name == f"hub_{meta.get('httpPort')}.json"
                    and meta.get("subclientType") == "hub" and dispatch_log.worker_alive(pid)):
                hubs.append(meta)
        if len(hubs) != 1:
            return {"status": "host_unknown"}
        info = hubs[0]
        port = info.get("httpPort")
        token = info.get("csrfToken")
        if type(port) is not int or not 0 < port < 65536 or not isinstance(token, str) or not token:
            return {"status": "endpoint_unavailable"}

        def query(method, request):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
            try:
                c.request("POST", "/exa.language_server_pb.LanguageServerService/"+method,
                          json.dumps(request).encode(), {"X-Codeium-Csrf-Token": token,
                          "X-Antigravity-Csrf-Token": token, "Content-Type": "application/json",
                          "Connect-Protocol-Version": "1"})
                response = c.getresponse()
                raw = response.read(8*1024*1024+1)
                if response.status != 200 or len(raw) > 8*1024*1024:
                    raise ValueError
                return json.loads(raw)
            finally:
                c.close()

        scope = [workspace.resolve().as_uri()] if workspace else []
        states = query("GetMcpServerStates", {})
        matches = [s["spec"] for s in states.get("states", []) if s["spec"].get("serverName") == local["server"]]
        if len(matches) != 1:
            return {"status": "registration_unknown"}
        config = Path(matches[0].get("configPath", ""))
        canonical = target/"mcp_config.json"
        # Only the home component may be an alias. Reject redirected plugin
        # directories and alternate registrations that point to the same file.
        if (config not in (canonical, home/canonical.relative_to(root.parent))
                or config.is_symlink() or config.resolve() != canonical):
            return {"status": "registration_unknown"}
        budget = query("GetTokenBase", {"cascadeConfig": {}, "workspaceUris": scope})
        result = analyze(local, states, budget)
        result["scope"] = "workspace" if workspace else "global"
        return result
    except (OSError, RuntimeError, http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        return {"status": "host_unknown"}
