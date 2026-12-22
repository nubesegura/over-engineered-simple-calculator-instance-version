"""AWS components diagram of the instance backend (docs/architect_components.drawio).

Run from anywhere:
    python scripts/diagrams/architect_components.py [<html-output-dir>]
    python scripts/diagrams/architect_components.py --check   exit 1 when the committed file is stale
Writes docs/architect_components.drawio and architect_components.html (viewer page used to export
docs/architect_components.png with headless Chrome; default folder: scripts/diagrams/).
--check builds the diagram in memory and compares it byte for byte with docs/architect_components.drawio;
it writes nothing and needs no browser.
Coordinates are absolute and every arrow is routed by hand (see drawio_lib.py).
"""

import argparse
import sys
from html import escape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from drawio_lib import CAT, ICON, NAVY, Diagram, viewer_html  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs" / "architect_components.drawio"
PARSER = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
PARSER.add_argument(
    "html_dir",
    nargs="?",
    type=Path,
    default=Path(__file__).resolve().parent,
    help="folder of the viewer page architect_components.html (default: scripts/diagrams/)",
)
PARSER.add_argument(
    "--check", action="store_true", help="compare with the committed file, write nothing"
)
ARGS = PARSER.parse_args()
HTML_DIR = ARGS.html_dir
ENV = "&lt;env&gt;"

W, H = 3140, 2790
d = Diagram("Instance backend AWS components", W, H)


def shape_icon(cid, cx, cy, shape, cat, label):
    """AWS icon drawn as a direct shape (for services without a resourceIcon), label below."""
    st = (
        "sketch=0;outlineConnect=0;html=1;whiteSpace=nowrap;aspect=fixed;fontSize=13;pointerEvents=1;"
        f"fontColor={NAVY};fillColor={CAT[cat]};strokeColor=none;dashed=0;shape=mxgraph.aws4.{shape};"
        "verticalLabelPosition=bottom;verticalAlign=top;align=center;labelPosition=center;"
    )
    d.cells.append(
        f'<mxCell id="{cid}" value="{escape(label, quote=True)}" style="{st}" vertex="1" parent="1">'
        f'<mxGeometry x="{cx - ICON // 2}" y="{cy - ICON // 2}" width="{ICON}" height="{ICON}" as="geometry"/></mxCell>'
    )


def small(cid, x, y, w, h, label, dashed=False, stroke="#8C4FFF", fill="#f5f0ff"):
    d.box(
        cid,
        x,
        y,
        w,
        h,
        label,
        fill=fill,
        stroke=stroke,
        dashed=dashed,
        valign="middle",
        align="center",
        bold=False,
        fs=12,
    )


d.box(
    "title",
    40,
    20,
    3060,
    60,
    f"Over-engineered calculator, instance backend - AWS components ({ENV} = dev or prod) - dev deployed and tested 2026-12-22, prod never deployed",
    fill=NAVY,
    stroke=NAVY,
    fcolor="#ffffff",
    fs=22,
    valign="middle",
)

# ---- containers -------------------------------------------------------------------------------
d.box(
    "acct",
    360,
    110,
    2420,
    2010,
    f"AWS account ({ENV}) - region us-east-2",
    stroke=NAVY,
    sw=3,
    fs=16,
)
d.box(
    "shared",
    400,
    160,
    700,
    230,
    "Shared-resources repository (DNS, certificate)",
    fill="#fafafa",
    stroke="#7f7f7f",
    dashed=True,
    fs=13,
)
d.box(
    "base",
    1150,
    160,
    1590,
    230,
    "Accounts baseline and add-ons repositories (owned elsewhere)",
    fill="#fafafa",
    stroke="#7f7f7f",
    dashed=True,
    fs=13,
)
d.box(
    "vpc",
    400,
    430,
    1220,
    1290,
    f"VPC vpc-useast2-oecalc-instance-{ENV} (foundation root, NetworkStack: VPC, subnets, gateways, endpoints) - dev 10.51.0.0/24, prod 10.52.0.0/24, 2 AZs<br>"
    "ALB, Auto Scaling group, launch template and instances belong to the app root, AppStack (orange labels)",
    fill="#f4f9ff",
    stroke="#8C4FFF",
    fs=14,
    valign="bottom",
)
d.box(
    "pub",
    440,
    470,
    1140,
    370,
    "Public subnets a, b (ALB nodes, NAT gateway in a)",
    fill="#ffffff",
    stroke="#7AA116",
    fs=13,
)
d.box(
    "priv",
    440,
    880,
    790,
    790,
    "Private subnets a, b - no public IPv4, 0.0.0.0/0 to the NAT gateway",
    fill="#ffffff",
    stroke="#147EBA",
    fs=13,
    valign="bottom",
)
d.box(
    "asg",
    470,
    920,
    730,
    560,
    f"App root: Auto Scaling group asg-useast2-oecalc-instance-{ENV}<br>dev 1-2 t4g.micro, prod 2-4 t4g.small (standard credits)",
    fill="#fff7ef",
    stroke="#ED7100",
    fs=13,
    valign="bottom",
    align="center",
)
d.box(
    "suba",
    500,
    960,
    320,
    230,
    "Private subnet a (AZ a)",
    fill="#ffffff",
    stroke="#147EBA",
    fs=12,
    bold=False,
)
d.box(
    "subb",
    850,
    960,
    320,
    230,
    "Private subnet b (AZ b)",
    fill="#ffffff",
    stroke="#147EBA",
    fs=12,
    bold=False,
)
d.box(
    "switch",
    1650,
    430,
    380,
    230,
    "Dev only: NAT switch (NetworkStack)",
    fill="#fffdf5",
    stroke="#ED7100",
    dashed=True,
    fs=13,
)
d.box(
    "addons",
    1650,
    860,
    380,
    200,
    "Add-ons repository (artifacts bucket)",
    fill="#fafafa",
    stroke="#7f7f7f",
    dashed=True,
    fs=13,
    valign="bottom",
)
d.box(
    "data",
    2070,
    430,
    670,
    1290,
    "Foundation root, DataStack: key, data and messaging",
    fill="#ffffff",
    stroke="#C925D1",
    fs=14,
    valign="bottom",
)
d.box(
    "cross",
    400,
    1770,
    2340,
    310,
    "Cross-cutting: delivery, observability, keys and access",
    fill="#ffffff",
    stroke="#E7157B",
    fs=14,
    align="right",
)
d.box(
    "webpage",
    40,
    820,
    280,
    230,
    "Webpage repository",
    fill="#fafafa",
    stroke="#7f7f7f",
    dashed=True,
    fs=13,
    valign="bottom",
)

# ---- external actors ----------------------------------------------------------------------------
UX, UY = 150, 640
d.icon("users", UX, UY, "users", "user", "Users<br>web page in a browser", lab="above")
d.icon("cog", UX, 930, "cognito", "sec", "Cognito user pool<br>ID token issuer")
d.box(
    "gh",
    40,
    1885,
    260,
    90,
    "GitHub Actions<br>deploy-dev, deploy-prod,<br>destroy-dev (dev only)",
    fill="#f1f5f9",
    stroke="#334155",
    valign="middle",
    align="center",
    bold=False,
    fs=13,
)
d.box(
    "email",
    2830,
    1375,
    270,
    90,
    "Support email<br>(SNS subscription)",
    fill="#f1f5f9",
    stroke="#334155",
    valign="middle",
    align="center",
    bold=False,
    fs=13,
)

# ---- shared resources and baseline ---------------------------------------------------------------
d.icon("r53", 560, 270, "route_53", "net", "Route 53 weighted alias<br>api.&lt;web domain&gt;")
d.icon(
    "acm", 900, 270, "certificate_manager_3", "sec", "ACM certificate<br>SSM api-certificate-arn"
)
d.icon(
    "deploy",
    1330,
    270,
    "identity_and_access_management",
    "sec",
    "Accounts baseline: deploy<br>role, permissions boundary",
)
d.icon(
    "artname",
    1700,
    270,
    "systems_manager",
    "mgmt",
    "Add-ons: SSM names of<br>both shared buckets",
)
d.icon(
    "logs",
    2090,
    270,
    "s3",
    "storage",
    "Shared ALB log bucket<br>(add-ons repository)",
    lab="above",
)
d.icon("ami", 2440, 270, "systems_manager", "mgmt", "AWS public SSM parameter<br>AL2023 arm64 AMI")

# ---- VPC: public subnets ----------------------------------------------------------------------------
ALBX, ALBY = 620, 640
d.icon(
    "alb",
    ALBX,
    ALBY,
    "elastic_load_balancing",
    "net",
    f"App root: alb-useast2-oecalc-instance-{ENV}<br>HTTPS 443, TLS 1.3, access logs",
    lab="above",
)
small(
    "nat",
    760,
    700,
    260,
    100,
    f"NAT gateway nat-...-{ENV}<br>+ Elastic IP, AZ a; dev on<br>08:00-22:00 (America/Panama)",
)
small("igw", 1080, 700, 240, 100, f"Internet gateway<br>igw-...-instance-{ENV}")

# ---- VPC: private subnets -----------------------------------------------------------------------------
d.icon("ec2a", 660, 1060, "ec2", "compute", "Instance, AZ a<br>API + history worker")
d.icon("ec2b", 1010, 1060, "ec2", "compute", "Instance, AZ b<br>API + history worker")
small(
    "lt",
    540,
    1250,
    590,
    110,
    f"App root: launch template lt-useast2-oecalc-instance-{ENV}<br>IMDSv2, no key, no public IP, gp3 8 GiB encrypted,<br>"
    "HTTPS 8443 self-signed RSA 2048",
    stroke="#ED7100",
    fill="#ffffff",
)
small("s3gw", 1270, 885, 290, 90, "Gateway endpoint S3<br>bundle and OS repositories")
small("ddbgw", 1270, 1080, 290, 90, "Gateway endpoint DynamoDB<br>history table only")
small("flog", 1270, 1560, 290, 90, "Prod only: VPC flow logs<br>log group, data key (CMK)")

# ---- column between the VPC and the data stack -----------------------------------------------------------
d.icon("lmb", 1745, 535, "lambda", "compute", "natswitch function<br>on / off, custom res.")
shape_icon(
    "sched",
    1935,
    535,
    "eventbridge_scheduler",
    "integ",
    "3 schedules: 08:00 on,<br>08:15 check, 22:00 off",
)
small(
    "apis",
    1690,
    690,
    320,
    130,
    "Regional AWS endpoints (public)<br>EventBridge, SQS, CloudWatch, SSM,<br>CloudFormation, ELB, Auto Scaling,<br>"
    "X-Ray (prod), Cognito keys",
    stroke="#232F3E",
    fill="#f8fafc",
)
d.icon("art", 1840, 930, "s3", "storage", "Artifacts bucket: bundle and<br>packaged templates")

# ---- data and messaging ----------------------------------------------------------------------------
DX = 2210
d.icon(
    "evb",
    DX,
    560,
    "eventbridge",
    "integ",
    f"evb-...-instance-{ENV}<br>bus, archive, 2 rules",
    lab="above",
)
d.icon("sqs", DX, 840, "sqs", "integ", "History queue<br>4 days, 3 receives")
d.icon("dlq", 2420, 840, "sqs", "integ", "History DLQ<br>14 days")
d.icon("edlq", 2620, 840, "sqs", "integ", "Events DLQ<br>14 days")
d.icon("ddb", DX, 1125, "dynamodb", "db", f"tb-...-history-{ENV}<br>on-demand, CMK")
d.icon("bkp", 2470, 1125, "backup", "storage", "AWS Backup 35 days<br>+ PITR (prod only)")
d.icon("sns", DX, 1420, "sns", "integ", f"sns-...-alerts-{ENV}<br>alarms and errors")
d.icon(
    "kms",
    2470,
    1605,
    "key_management_service",
    "sec",
    f"KMS key (CMK)<br>alias/kms-...-instance-{ENV}",
)

# ---- cross-cutting band -----------------------------------------------------------------------------
BY = 1930
xs = [530, 820, 1110, 1400, 1690, 1980, 2270]
d.icon(
    "cfn",
    xs[0],
    BY,
    "cloudformation",
    "mgmt",
    f"Root stacks foundation, app<br>stk-...-instance-&lt;root&gt;-{ENV}",
)
d.icon(
    "cw",
    xs[1],
    BY,
    "cloudwatch_2",
    "mgmt",
    "CloudWatch: api, worker, system<br>logs, 16 alarms, dev mute rule",
)
d.icon(
    "iam",
    xs[3],
    BY,
    "identity_and_access_management",
    "sec",
    "Instance and switch roles<br>least privilege",
)
d.icon("ssm", xs[2], BY, "systems_manager", "mgmt", "Session Manager<br>no SSH, no port 22")
d.icon(
    "sdoc", xs[4], BY, "systems_manager", "mgmt", "Own session document<br>and session log group"
)
d.icon("xray", xs[5], BY, "xray", "mgmt", "X-Ray via agent OTLP<br>(prod only, ~5 %)")
d.icon(
    "par",
    xs[6],
    BY,
    "systems_manager",
    "mgmt",
    "SSM backend parameters<br>dns-name, hosted-zone-id",
)

# ---- arrows ---------------------------------------------------------------------------------------
d.edge("users", "r53", (0, 0.5), (0, 0.5), [(70, UY), (70, 270)], num=1, dashed=True, lp=0.6)
d.edge("users", "alb", (1, 0.5), (0, 0.5), num=2, lp=-0.6)
d.edge("users", "cog", (0.5, 1), (0.5, 0), num=3, dashed=True)
d.edge("alb", "asg", (0.5, 1), ((ALBX - 470) / 730, 0), num=4, lp=-0.5)
d.edge("asg", "s3gw", (1, (930 - 920) / 560), (0, 0.5), num=5, lp=0.1)
d.edge("s3gw", "art", (1, 0.5), (0, (930 - 891) / 78), num=6, lp=-0.6)
d.edge("asg", "ddbgw", (1, (1125 - 920) / 560), (0, 0.5), num=7, lp=0.1)
d.edge("ddbgw", "ddb", (1, 0.5), (0, 0.5), num=8, lp=-0.5)
d.edge("asg", "nat", ((890 - 470) / 730, 0), ((890 - 760) / 260, 1), num=9, lp=0.6)
d.edge("nat", "igw", (1, 0.5), (0, 0.5), num=10)
d.edge("igw", "apis", (1, 0.5), (0, (750 - 690) / 130), num=11, lp=-0.4)
d.edge("evb", "sqs", (0.5, 1), (0.5, 0), num=12, dashed=True)
d.edge("sqs", "dlq", (1, 0.5), (0, 0.5), num=13, dashed=True)
d.edge(
    "evb",
    "sns",
    (1, 0.5),
    (0.5, 0),
    [(2710, 560), (2710, 1340), (DX, 1340)],
    num=14,
    dashed=True,
    lp=-0.5,
)
d.edge("sns", "email", (1, 0.5), (0, 0.5), num=15, dashed=True, lp=0.4)
d.edge("gh", "cfn", (1, 0.5), (0, 0.5), num=16)
d.edge("sched", "lmb", (0, 0.5), (1, 0.5), num=17, dashed=True)
d.edge("lmb", "nat", (0, 0.5), ((890 - 760) / 260, 0), [(890, 535)], num=18, dashed=True, lp=-0.3)
# deploy order: foundation root (DataStack, then NetworkStack), then app root; packaged templates and bundle
d.edge(
    "cfn",
    "data",
    (0.75, 0),
    ((2400 - 2070) / 670, 1),
    [(549.5, 1745), (2400, 1745)],
    num=19,
    dashed=True,
    lp=0.6,
)
d.edge("cfn", "vpc", (0.5, 0), ((530 - 400) / 1220, 1), num=20, dashed=True)
d.edge("cfn", "asg", (0.12, 0), ((500.36 - 470) / 730, 1), num=21, dashed=True, lp=0.6)
d.edge(
    "art",
    "cfn",
    (1, 0.5),
    (1, 0.5),
    [(2050, 930), (2050, 1760), (620, 1760), (620, 1930)],
    num=22,
    dashed=True,
    lp=-0.3,
)

d.edge(
    "alb",
    "logs",
    (1, 0.5),
    (0.5, 1),
    [(800, ALBY), (800, 410), (2090, 410)],
    num=23,
    lp=0.3,
)

# ---- legend and notes ------------------------------------------------------------------------------
LY = 2170
d.box("legend", 40, LY, 3060, 580, "Legend and notes", fill="#f8fafc", stroke=NAVY, fs=16)
left = (
    "<b>Request path</b><br>"
    "[1] The browser resolves api.&lt;web domain&gt;; the shared-resources weighted alias points at this ALB (dotted: DNS).<br>"
    "[2] HTTPS 443 with the Cognito ID token.<br>"
    "[3] Users sign in through the web page and receive the ID token (dotted: identity).<br>"
    "[4] ALB forwards to the target group, HTTPS 8443; health GET /api/instance/v1/health every 10 s.<br>"
    "[23] The ALB writes its access logs to the shared add-ons bucket, outside this repository (prefix &lt;repository&gt;/&lt;env&gt;).<br><br>"
    "<b>Outbound from the private subnets (no public IPv4 on instances)</b><br>"
    "[5] [6] Bootstrap downloads the bundle (SHA-256 checked) and OS packages through the S3 gateway endpoint.<br>"
    "[7] [8] The worker writes and the API reads the history table through the DynamoDB gateway endpoint.<br>"
    "[9] [10] [11] Everything else leaves through the NAT gateway (AZ a) and the internet gateway to the regional<br>"
    "public endpoints: EventBridge, SQS, CloudWatch Logs and metrics, SSM, CloudFormation signals, ELB target health,<br>"
    "Auto Scaling lifecycle, X-Ray (prod) and the Cognito key set. Prod: if AZ a fails, calculations fail.<br><br>"
    "<b>Dev only: NAT switch</b><br>"
    "[17] EventBridge Scheduler (America/Panama) invokes the function: on 08:00, check 08:15, off 22:00; DLQ, Errors alarm.<br>"
    "[18] The function creates or deletes the NAT gateway and the 0.0.0.0/0 route; the Elastic IP stays in the stack."
)
right = (
    "<b>Asynchronous flow and alerts</b><br>"
    "[12] Rule calc-performed delivers CalculationPerformed to the history queue; the worker polls it (via [9]).<br>"
    "[13] After 3 failed receives a message moves to the history DLQ (alarm). Undelivered events go to the events DLQ.<br>"
    "[14] Rule internal-errors sends InternalErrorOccurred to the alerts topic; alarms and filtered default-bus rules<br>"
    "publish there too. [15] The topic emails the support address (confirmed subscription).<br>"
    "[16] GitHub Actions assumes the deploy role through OIDC (push to develop or main when DEPLOY_ON_PUSH is true, or manual).<br>"
    "It creates, checks and executes change sets: foundation root, then app root. Destroy DEV removes app, then foundation.<br>"
    "[19] [20] Foundation root: nested DataStack, then NetworkStack (receives KeyArn). [21] App root: nested AppStack.<br>"
    "The deploy script reads the foundation outputs and passes them to the app root as parameters: no exports.<br>"
    "[22] Packaged templates and the instance bundle go to the artifacts bucket (name read from the add-ons SSM parameter).<br><br>"
    "<b>Notes</b><br>"
    "Security groups: ALB in 443 from anywhere, out 8443 to instances; instances in 8443 from the ALB only, out 443.<br>"
    "Dev night 22:00-08:00: calculations return 500, logs wait on disk, no Session Manager or deployments; the<br>"
    "path-dependent alarms are muted until 08:20. Prod NAT gateway and route are stack resources, always on.<br>"
    "Logs 14 days (dev) / 90 days (prod); ALB access logs go to the shared add-ons bucket (retention set there, 90 days on 2026-12-22).<br>"
    "CMK on table, history and events queues, topic, backups and the prod log groups (NAT switch DLQ: SSE-SQS).<br>"
    "The deploy script leaves the VPC default security group without rules.<br>"
    "Prod stack policy on the foundation root and DataStack: no replace or delete of the table, key or backup vault.<br>"
    "An app root rollback is mailed. Instances use outbound HTTPS through the NAT gateway.<br>"
    "Solid arrow: request or data path. Dotted arrow: asynchronous, DNS, identity or control.<br>"
    "Dashed group: owned by another repository, or dev only. 'prod only' marks resources that exist only in prod.<br>"
    "Dev was deployed from these templates and tested end to end on 2026-12-22; prod has never been deployed."
)
d.text("legL", 70, LY + 50, 1480, 520, left, fs=15)
d.text("legR", 1590, LY + 50, 1490, 520, right, fs=15)

xml = d.xml()
if ARGS.check:
    # Same bytes as the write below (UTF-8, LF); nothing is written.
    if not OUT.is_file() or OUT.read_bytes() != xml.encode("utf-8"):
        print(
            "FAIL docs/architect_components.drawio is stale: run python scripts/diagrams/architect_components.py"
        )
        sys.exit(1)
    print("OK docs/architect_components.drawio is up to date")
    sys.exit(0)
OUT.write_text(xml, encoding="utf-8", newline="\n")
HTML_DIR.mkdir(parents=True, exist_ok=True)
(HTML_DIR / "architect_components.html").write_text(
    viewer_html(xml, W, H), encoding="utf-8", newline="\n"
)
print("written", OUT, W, H)
