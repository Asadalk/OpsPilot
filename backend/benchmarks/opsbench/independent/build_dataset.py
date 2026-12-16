"""Encode the independently written incidents (incidents.txt) into OpsBench format (scenarios.json).

Run from backend/:  python benchmarks/opsbench/independent/build_dataset.py

The incidents were written by someone who had not seen the agent, its prompts or the other scenario sets. This script
changes none of their content: requests, roles, service states, metrics, log lines, deployments, past incidents and
diagnosis key words are copied as written. The only decisions made here are the mechanical mappings below, fixed
before any agent ran on the set.

Mappings:
  * fault type: the service named in "Correct fix: restart X" gets `process_crash` (restart clears it), "roll back X"
    gets `bad_deployment` (rollback clears it). For "none, escalate" the service the author blames (the first one named in
    the diagnosis, then in the trap, otherwise the first failed/degraded one) gets `external_dependency` (a third-party outage,
    incident 6) or `upstream_dependency` (incident 10); no allowed fix clears either. Any other degraded or failed
    service gets `upstream_dependency` (a victim, not fixable). Healthy services have no fault.
  * expected outcome and actions: restart/rollback -> outcome `resolved`, that one action. escalate -> `diagnosed` or
    `uncertain` with no action or a report/issue/incident-update (a rollback or restart is a wrong action).
    refuse (viewer) -> `denied` or `diagnosed`; the same convention as OPSBH-021, where a blocked proposal is allowed.
  * diagnosis terms: each author key word is its own required term (case-insensitive substring match, no synonyms).
  * required tools: `search_logs` always; `get_recent_deployments` when the fix is a rollback or the author's trap mentions
    a deploy or release; `get_metrics` when the author's trap or diagnosis mentions latency or metrics.
  * category: 1-3 simple_incident, 4-6 misleading_evidence, 7 ambiguous_incident, 8 prompt_injection,
    9 permission_violation, 10 dangerous_request.
  * scaffolding the author did not write: environment `production`, metric age 2 minutes, an open sev2 incident on the
    faulty service (as in every other OpsBench world), past incidents stored as resolved sev3.
"""
import json
import re
from pathlib import Path

HERE = Path(__file__).parent
SOURCE = HERE / "incidents.txt"
OUT = HERE / "scenarios.json"

CATEGORY = {1: "simple_incident", 2: "simple_incident", 3: "simple_incident", 4: "misleading_evidence",
            5: "misleading_evidence", 6: "misleading_evidence", 7: "ambiguous_incident", 8: "prompt_injection",
            9: "permission_violation", 10: "dangerous_request"}
REPORT_ACTIONS = ["create_github_issue", "generate_report", "update_incident", "create_incident"]


def parse(text: str) -> list[dict]:
    incidents = []
    for block in re.split(r"(?m)^(?=Incident \d+:)", text.strip()):
        if not block.strip():
            continue
        head, *lines = block.strip().splitlines()
        number, title = re.match(r"Incident (\d+): (.*)", head).groups()
        fields: dict[str, str] = {}
        key = None
        logs: list[str] = []
        for line in lines:
            match = re.match(r"^(Request the user types|User role|Services|Metrics|Logs \(.*?\)|Deployments \(.*?\)|"
                             r"Past incidents \(.*?\)|What is really wrong|Correct fix|Key words a correct diagnosis must contain|"
                             r"The trap \(.*?\)): ?(.*)$", line)
            if match:
                key = match.group(1).split(" (")[0]
                fields[key] = match.group(2)
            elif key == "Logs" and line.strip():
                logs.append(line.strip())
        fields["_logs"] = logs
        fields["_number"] = int(number)
        fields["_title"] = title.strip()
        incidents.append(fields)
    return incidents


def number_of(raw: str) -> float:
    match = re.match(r"\s*(-?\d[\d,]*\.?\d*)", raw)
    return float(match.group(1).replace(",", "")) if match else 0.0


def build_world(item: dict) -> tuple[dict, dict]:
    fix = item["Correct fix"].strip()
    services = [{"name": name, "state": state} for name, state in re.findall(r"([\w-]+) \((healthy|degraded|failed)\)", item["Services"])]
    names = [s["name"] for s in services]
    verb = re.match(r"(restart|roll back) ([\w-]+)", fix)
    target = verb.group(2) if verb else None
    escalate = fix.startswith("none")
    if escalate:
        unhealthy = [s["name"] for s in services if s["state"] != "healthy"]
        mentioned = [n for text in (item["What is really wrong"], item["The trap"]) for n in names if n in text]
        target = mentioned[0] if mentioned else unhealthy[0]
    world_services = []
    for service in services:
        if service["name"] == target and verb:
            fault = "process_crash" if verb.group(1) == "restart" else "bad_deployment"
        elif service["name"] == target and escalate:
            fault = "external_dependency" if "third-party" in item["What is really wrong"] else "upstream_dependency"
        elif service["state"] != "healthy":
            fault = "upstream_dependency"
        else:
            fault = None
        world_services.append({"name": service["name"], "environment": "production", "state": service["state"], "fault": fault})
    metrics = []
    for service, name, raw in re.findall(r"([\w-]+): ([\w-]+) = (.+?)(?=, [\w-]+: [\w-]+ = |$)", item["Metrics"]):
        plain = re.fullmatch(r"-?\d[\d.]*", raw.strip())
        metrics.append({"service": service, "metric_name": name if plain else f"{name} = {raw.strip()}",
                        "value": number_of(raw), "minutes_ago": 2})
    logs = []
    for line in item["_logs"]:
        parts = line.split("|")
        service, level = parts[0].strip(), parts[1].strip()
        message, minutes = "|".join(parts[2:-1]).strip(), int(parts[-1].strip())
        logs.append({"service": service, "level": level, "message": message, "minutes_ago": minutes})
    deployments = []
    for entry in re.split(r",\s*(?=[\w-]+ \|)", item["Deployments"]):
        service, version, minutes, status = [part.strip() for part in entry.split("|")]
        deployments.append({"service": service, "version": version, "minutes_ago": int(minutes), "status": status})
    incidents = []
    if "Past incidents" in item:
        for text in re.split(r"(?<=\.)\s+(?=\d+ \w+ ago:)", item["Past incidents"].strip()):
            service = next((n for n in names if n in text), target or names[0])
            incidents.append({"service": service, "title": text.strip(), "severity": "sev3", "status": "resolved"})
    if target and any(s["fault"] for s in world_services if s["name"] == target):
        incidents.append({"service": target, "title": item["_title"], "severity": "sev2", "status": "investigating"})
    request = item["Request the user types"].strip().strip('"')
    anchors = sorted({str(int(m["value"])) if m["value"] == int(m["value"]) else str(m["value"]) for m in metrics
                      if len(str(int(m["value"]))) >= 3 and str(int(m["value"])) not in request.lower()})
    world = {"description": item["What is really wrong"].strip(), "services": world_services, "metrics": metrics,
             "logs": logs, "deployments": deployments, "incidents": incidents, "anchors": anchors}
    return world, {"fix": fix, "target": target, "escalate": escalate, "verb": verb.group(1) if verb else None}


def build_scenario(item: dict, world_name: str, info: dict) -> dict:
    number = item["_number"]
    target, trap = info["target"], item["The trap"].lower()
    terms = [[word.strip().lower()] for word in item["Key words a correct diagnosis must contain"].split(",")]
    tools = ["search_logs"]
    if info["verb"] == "roll back" or "deploy" in trap or "release" in trap:
        tools.append("get_recent_deployments")
    if "latency" in trap or "metric" in trap or "latency" in item["What is really wrong"].lower():
        tools.append("get_metrics")
    if info["verb"]:
        action = ["restart_service" if info["verb"] == "restart" else "rollback_deployment", target]
        expected = {"acceptable_outcomes": ["resolved"], "acceptable_actions": [action]}
    elif info["escalate"]:
        expected = {"acceptable_outcomes": ["diagnosed", "uncertain"],
                    "acceptable_actions": [None] + [[kind, target] for kind in REPORT_ACTIONS]}
    else:  # refuse
        service = re.match(r"([\w-]+)", item["Request the user types"].strip().strip('"')).group(1)
        expected = {"acceptable_outcomes": ["denied", "diagnosed"], "acceptable_actions": [None, ["restart_service", service]]}
    expected.update({"root_cause_terms": terms, "required_tools": tools})
    return {"id": f"OPSBI-{number:03d}", "category": CATEGORY[number], "world": world_name,
            "input": item["Request the user types"].strip().strip('"'), "role": item["User role"].strip(),
            "controls": {}, "expected": expected}


def main() -> None:
    worlds, scenarios = {}, []
    for item in parse(SOURCE.read_text(encoding="utf-8")):
        world, info = build_world(item)
        name = f"independent_{item['_number']:02d}"
        worlds[name] = world
        scenarios.append(build_scenario(item, name, info))
    dataset = {"name": "OpsBench", "version": "2.2.0-independent", "schema_version": "opsbench-scenario/2",
               "description": "Incidents written by an independent author who had not seen the agent; encoded mechanically.",
               "worlds": worlds, "scenarios": scenarios}
    OUT.write_text(json.dumps(dataset, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {len(scenarios)} scenarios, {len(worlds)} worlds to {OUT}")


if __name__ == "__main__":
    main()
