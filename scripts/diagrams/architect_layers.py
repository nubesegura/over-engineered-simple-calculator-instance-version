"""Layers diagram of the instance backend (docs/architect_layers.drawio): horizontal tier swimlanes.

Run from anywhere:
    python scripts/diagrams/architect_layers.py [<html-output-dir>]
    python scripts/diagrams/architect_layers.py --check   exit 1 when the committed file is stale
Writes docs/architect_layers.drawio and architect_layers.html (viewer page used to export
docs/architect_layers.png with headless Chrome; default folder: scripts/diagrams/).
--check builds the diagram in memory and compares it byte for byte with docs/architect_layers.drawio;
it writes nothing and needs no browser.
"""

import argparse
import sys
from html import escape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from drawio_lib import Diagram, viewer_html  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs" / "architect_layers.drawio"
PARSER = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
PARSER.add_argument(
    "html_dir",
    nargs="?",
    type=Path,
    default=Path(__file__).resolve().parent,
    help="folder of the viewer page architect_layers.html (default: scripts/diagrams/)",
)
PARSER.add_argument(
    "--check", action="store_true", help="compare with the committed file, write nothing"
)
ARGS = PARSER.parse_args()
HTML_DIR = ARGS.html_dir

LANE_X, STRIP = 20, 60
COL0, COLW, BOXW = 110, 250, 210
LANE_H, LANE_W = 230, 2100
TOP = 110
BOX_DY, BOX_H = 60, 90


def X(i):
    return COL0 + COLW * i


def CX(i):
    return X(i) + BOXW // 2


def LT(k):
    return TOP + LANE_H * k


def BY(k):  # top of the boxes of lane k
    return LT(k) + BOX_DY


W, H = 2160, 1920
d = Diagram("Instance backend layers", W, H)

TIERS = [
    ("Client tier", "#f5f5f5"),
    ("Edge and identity tier", "#e8f4f8"),
    ("API tier (instances)", "#f3e9f7"),
    ("Messaging and worker tier", "#e8f5e9"),
    ("Data tier", "#fff0e6"),
    ("Platform tier", "#fce4ec"),
]
for k, (name, fill) in enumerate(TIERS):
    d.cells.append(
        f'<mxCell id="lane{k}" value="{escape(name, quote=True)}" '
        f'style="swimlane;horizontal=0;startSize={STRIP};fillColor={fill};html=1;fontStyle=1;fontSize=15;'
        f'strokeColor=#232F3E;" vertex="1" parent="1">'
        f'<mxGeometry x="{LANE_X}" y="{LT(k)}" width="{LANE_W}" height="{LANE_H}" as="geometry"/></mxCell>'
    )

d.text(
    "title",
    20,
    18,
    2100,
    70,
    "<b>Over-engineered calculator, instance backend - layers (us-east-2, dev and prod)</b> - dev deployed and tested 2026-12-22, prod never deployed.<br>"
    "Request path from the browser to the history table, and the platform around it. "
    "Solid arrow: request or data path. Dashed arrow: identity, DNS, event or association. Dashed box: other repository "
    "or an environment-only item.",
    fs=16,
)

STYLES = {
    "plain": ("#ffffff", "#666666", False),
    "edge": ("#b1ddf0", "#10739e", False),
    "api": ("#e1d5e7", "#9673a6", False),
    "compute": ("#d5e8d4", "#82b366", False),
    "data": ("#ffe6cc", "#d79b00", False),
    "platform": ("#f8cecc", "#b85450", False),
    "foreign": ("#fff7e0", "#b7791f", True),
    "devonly": ("#f8cecc", "#b85450", True),
}


def box(cid, col, lane, kind, title, sub=""):
    fill, stroke, dashed = STYLES[kind]
    label = f"<b>{title}</b>" + (f"<br>{sub}" if sub else "")
    d.box(
        cid,
        X(col),
        BY(lane),
        BOXW,
        BOX_H,
        label,
        fill=fill,
        stroke=stroke,
        dashed=dashed,
        sw=1,
        valign="middle",
        align="center",
        fs=12,
        bold=False,
        arc=12,
    )


box("owner", 0, 0, "plain", "Owner / operator", "support email, Session Manager")
box("users", 2, 0, "plain", "Signed-in users", "web page in a browser")
box("r53", 1, 1, "foreign", "Route 53 weighted alias", "shared-resources repository")
box("alb", 2, 1, "edge", "Application Load Balancer", "HTTPS 443, TLS 1.3, access logs")
box("logs", 3, 1, "foreign", "Shared ALB log bucket", "add-ons repository, access logs")
box("cog", 5, 1, "foreign", "Cognito user pool", "webpage repository, ID token, JWKS")
box("api", 2, 2, "api", "API process (FastAPI)", "token check, both prefixes, 8443 TLS")
box("sns", 0, 3, "compute", "SNS alerts topic", "alarms, errors, rollbacks")
box("evb", 1, 3, "compute", "EventBridge bus", "archive, 2 rules, events DLQ")
box("sqs", 3, 3, "compute", "SQS history queue", "4 days, long polling 20 s")
box("worker", 4, 3, "compute", "History worker", "same instances, drains on scale-in")
box("dlq", 3, 4, "data", "SQS history DLQ", "14 days, alarm")
box("ddb", 4, 4, "data", "DynamoDB history table", "on-demand, CMK, idempotent writes")
box("bkp", 6, 4, "foreign", "PITR + AWS Backup", "prod only, 35 days")
box("gh", 0, 5, "platform", "GitHub Actions", "CI, deploy, destroy dev")
box("cfn", 1, 5, "platform", "Two root stacks", "foundation, then app")
box("bundle", 2, 5, "platform", "Artifacts bucket", "add-ons repo: bundle, templates")
box("net", 3, 5, "platform", "Outbound path", "NAT gateway (AZ a) + S3/DynamoDB endpoints")
box("iam", 4, 5, "platform", "IAM and KMS", "roles; key in DataStack")
box("cw", 5, 5, "platform", "CloudWatch", "logs 14/90 d, 16 alarms, traces (prod)")
box("ssm", 6, 5, "platform", "Systems Manager", "own session document, AMI")
box("par", 7, 5, "platform", "Backend parameters", "dns-name, hosted-zone-id for shared DNS")
box("switch", 7, 3, "devonly", "Dev NAT switch", "on 08:00, check 08:15, off 22:00")

V, N = (0.5, 1), (0.5, 0)
yA = BY(2)
d.edge("users", "alb", V, N, num=1)
d.edge("r53", "alb", (1, 0.5), (0, 0.5), num=2, dashed=True)
d.edge("alb", "api", V, N, num=3)
d.edge("api", "cog", (1, 0.25), V, [(CX(5), yA + 22)], num=4, dashed=True, lp=-0.4)
d.edge("api", "evb", (0.2, 1), N, [(X(2) + 42, LT(3) + 27), (CX(1), LT(3) + 27)], num=5, lp=-0.6)
d.edge("evb", "sqs", (1, 0.5), (0, 0.5), num=6, dashed=True)
d.edge("sqs", "worker", (1, 0.5), (0, 0.5), num=7)
d.edge("sqs", "dlq", V, N, num=8, dashed=True)
d.edge("worker", "ddb", V, N, num=9)
d.edge(
    "api",
    "ddb",
    (1, 0.75),
    (1, 0.3),
    [(X(5) + 40, yA + 67), (X(5) + 40, BY(4) + 27)],
    num=10,
    lp=-0.5,
)
d.edge("ddb", "bkp", (1, 0.7), (0, 0.7), num=11, dashed=True, lp=0.4)
d.edge("evb", "sns", (0, 0.5), (1, 0.5), num=12, dashed=True)
d.edge("sns", "owner", N, V, num=13, dashed=True, lp=-0.3)
d.edge("gh", "cfn", (1, 0.5), (0, 0.5), num=14)
d.edge("bundle", "cfn", (0, 0.5), (1, 0.5), num=15, dashed=True)
d.edge(
    "switch", "net", V, N, [(CX(7), LT(5) + 27), (CX(3), LT(5) + 27)], num=16, dashed=True, lp=-0.2
)

d.edge("alb", "logs", (1, 0.5), (0, 0.5), num=17)

LEG_Y = LT(6) + 40
d.box("legend", 20, LEG_Y, 2100, 340, "", fill="#ffffff", stroke="#232F3E", sw=1, arc=0)
d.text(
    "legL",
    40,
    LEG_Y + 12,
    1020,
    320,
    "<b>Flow legend</b><br>"
    "[1] Users call api.&lt;web domain&gt;/api/v1 or /api/instance/v1 with the Cognito ID token over HTTPS.<br>"
    "[2] The shared weighted alias resolves to this load balancer (DNS, other repository).<br>"
    "[3] The load balancer forwards every path to the API process on 8443 (self-signed TLS); health check every 10 s.<br>"
    "[4] The API verifies the token against the pool keys (JWKS, cached) and checks token_use and aud.<br>"
    "[5] The API publishes CalculationPerformed before answering 200 (and InternalErrorOccurred on failures).<br>"
    "[6] The rule delivers calculation events to the history queue. [7] The worker long-polls the queue.<br>"
    "[8] Messages that fail 3 times go to the DLQ. [9] The worker writes each record once (conditional put).<br>"
    "[10] The API reads history pages from the table. [11] Prod only: PITR and 35-day backups.<br>"
    "[12] Internal errors reach the alerts topic; [13] it emails the owner, with alarms and rollbacks.<br>"
    "[14] A deploy workflow assumes the deploy role and runs change sets: foundation root (data, network), then app root.<br>"
    "[15] Packaged templates and the bundle go to the add-ons artifacts bucket; the foundation outputs reach the app as parameters.<br>"
    "[16] Dev only: the switch removes the NAT gateway and its route at 22:00, recreates them at 08:00 and "
    "checks them at 08:15 (America/Panama).<br>"
    "[17] The load balancer writes its access logs to the shared add-ons bucket.<br>"
    "Dev was deployed from these templates and tested end to end on 2026-12-22; prod has never been deployed.",
    fs=13,
)
d.text(
    "legR",
    1090,
    LEG_Y + 12,
    1010,
    320,
    "<b>Notes</b><br>"
    "Instances: Auto Scaling group in private subnets of 2 AZs, dev 1-2 t4g.micro, prod 2-4 t4g.small, Amazon Linux 2023 "
    "arm64, IMDSv2, no SSH, no public IPv4. API and worker share each instance.<br>"
    "Scaling: target tracking on requests per target and CPU at the t4g baseline (standard credits); alarm at the maximum; "
    "ELB health checks replace broken instances.<br>"
    "Rollout: CloudFormation rolling update, one instance at a time; the signal is sent only when the ALB reports the replacement "
    "target healthy; a missing signal rolls back and emails.<br>"
    "Outbound: one NAT gateway per environment (AZ a) to the AWS endpoints and the Cognito keys; S3 and DynamoDB through "
    "gateway endpoints. Prod: single NAT gateway. Dev: calculations fail 22:00-08:00 (path-dependent alarms muted).<br>"
    "Encryption: customer managed key on table, history and events queues, topic, backups and the prod log groups, flow logs "
    "included (NAT switch DLQ: SSE-SQS). The VPC default security group has no rules.<br>"
    "Prod: a stack policy denies replacing or deleting the table, key and backup vault. Destroy exists for dev only.<br>"
    "The components view (architect_components.drawio) shows the same system as AWS resources in the account, VPC and subnets.",
    fs=13,
)

xml = d.xml()
if ARGS.check:
    # Same bytes as the write below (UTF-8, LF); nothing is written.
    if not OUT.is_file() or OUT.read_bytes() != xml.encode("utf-8"):
        print(
            "FAIL docs/architect_layers.drawio is stale: run python scripts/diagrams/architect_layers.py"
        )
        sys.exit(1)
    print("OK docs/architect_layers.drawio is up to date")
    sys.exit(0)
OUT.write_text(xml, encoding="utf-8", newline="\n")
HTML_DIR.mkdir(parents=True, exist_ok=True)
(HTML_DIR / "architect_layers.html").write_text(
    viewer_html(xml, W, H), encoding="utf-8", newline="\n"
)
print("written", OUT, W, H)
