"""Reviewable synthetic corpus content (SRS §4.1). Facts are fixed text, never model-generated."""
from __future__ import annotations

# Each document: filename, title, type, product, version, effective_date, sections [(heading, [paragraphs])]
# For PDFs each section is rendered on its own page (page numbers are 1-indexed in order).

REQUIRED: list[dict] = [
    {
        "filename": "metric_definitions_v2.pdf", "title": "Metric Definitions v2.0", "type": "metric_definition",
        "product": "All", "version": "2.0", "effective_date": "2026-04-01",
        "sections": [
            ("Gross Bookings", [
                "Metric Definitions version 2.0 is owned by Revenue Analytics and is effective from 2026-04-01. It replaces Metric Definitions version 1.0 for all reporting periods that start on or after the effective date.",
                "Gross Bookings: the sum of quantity times unit price after discount. For each order line, gross bookings equal quantity × price × (1 - discount), where the discount is expressed as a fraction of the list price.",
                "Gross bookings are first calculated in the order currency. Unit prices are stored in minor currency units, so analysts divide by 100 before presenting amounts in major units.",
            ]),
            ("Net Revenue", [
                "2. Revenue metrics. All revenue figures are reported in USD at quarterly FX rates.",
                "Net Revenue: gross bookings converted to USD, minus refunds in USD, excluding orders with status cancelled and orders flagged as test orders.",
                "In other words, Net Revenue is eligible gross bookings in USD minus USD refunds. Cancelled orders and test orders are excluded from Net Revenue in version 2.0. Refunds are attributed to the quarter and currency of the original order and are aggregated per order before they are joined to orders.",
            ]),
            ("FX Conversion", [
                "FX: every non-USD amount is converted with the currency-quarter USD factor. The factor for a currency and calendar quarter is read from the fx_rates table as USD per unit of the order currency.",
                "Amounts in USD use a factor of 1. A missing currency-quarter factor is reported as a data gap; it is never treated as 1 or as zero.",
            ]),
            ("Active Customers", [
                "Active Customers: the number of distinct eligible customers with at least one eligible order in the period. An eligible order is a completed order that is not a test order.",
                "Active customer counts are reported per region and calendar quarter. Customers with an unknown region are counted in a separate bucket.",
            ]),
        ],
    },
    {
        "filename": "metric_definitions_v1.pdf", "title": "Metric Definitions v1.0", "type": "metric_definition",
        "product": "All", "version": "1.0", "effective_date": "2025-01-01",
        "sections": [
            ("Gross Bookings", [
                "Metric Definitions version 1.0 was owned by Revenue Analytics and was effective from 2025-01-01.",
                "Gross Bookings in version 1.0 are the sum of quantity times unit price after discount for each order line.",
            ]),
            ("Net Revenue", [
                "Net Revenue (v1): eligible gross bookings minus refunds. Only cancelled orders were excluded from eligible gross bookings.",
                "Test orders were included in Net Revenue in version 1.0. This definition was superseded on 2026-04-01 by Metric Definitions version 2.0.",
            ]),
        ],
    },
    {
        "filename": "support_sla_v2.pdf", "title": "Support SLA v2.0", "type": "internal_policy",
        "product": "Support", "version": "2.0", "effective_date": "2026-04-01",
        "sections": [
            ("Scope", [
                "This service level agreement describes first-response commitments of the Support team for all paying customers. It applies to tickets opened through the support portal or by the duty lead.",
                "Severity is assigned by the support engineer who triages the ticket, using the impact and urgency guidance in the support handbook.",
            ]),
            ("Response SLA", [
                "Response SLA: P1 incidents receive a first response within 15 minutes. P2 incidents receive a first response within 4 hours. P3 requests receive a first response within 1 business day.",
                "Response times are measured from ticket creation to the first human response visible to the customer.",
            ]),
        ],
    },
    {
        "filename": "pricing_policy_emea_v2.html", "title": "EMEA Pricing Policy v2.0", "type": "internal_policy",
        "product": "All", "version": "2.0", "effective_date": "2026-04-01",
        "sections": [
            ("Overview", [
                "This policy defines standard commercial discounts for orders booked by customers in the EMEA region. Discounts are recorded on each order in basis points.",
                "Sales managers may not combine the standard discount with other promotional discounts unless Finance approves the exception in writing.",
            ]),
            ("Policy Change", [
                "Policy Change: the standard EMEA discount was raised from 5% to 15% on 2026-04-01. The new discount applies to all EMEA orders dated on or after 2026-04-01.",
                "Any change in EMEA revenue observed after 2026-04-01 is associated with this policy change; the association is not proof of causality and must be analysed together with order volumes.",
            ]),
        ],
    },
    {
        "filename": "wiki_escalation_process.html", "title": "Wiki: Escalation Process", "type": "wiki_export",
        "product": "Support", "version": "1.0", "effective_date": "2025-01-01",
        "sections": [
            ("Overview", [
                "This wiki page explains how support engineers escalate customer incidents to the duty lead. The duty lead coordinates engineering, communications and customer updates.",
                "Engineers record every escalation in the incident ticket, including the time the duty lead was notified.",
            ]),
            ("Escalation", [
                "Escalation: for a P1 incident, notify the duty lead within 15 minutes of detection. For a P2 incident, notify the duty lead within 4 hours of detection.",
                "Lower-severity tickets follow the normal queue and are reviewed at the daily triage meeting.",
            ]),
        ],
    },
    {
        "filename": "analytics_suite_v2.md", "title": "Analytics Suite 2.0 Product Guide", "type": "product_doc",
        "product": "Analytics Suite", "version": "2.0", "effective_date": "2026-07-01",
        "sections": [
            ("Overview", [
                "Analytics Suite 2.0 adds governed dashboards, scheduled summaries and shared metric definitions to the analytics workspace.",
                "Workspace administrators enable Analytics Suite per region and assign seats to named users.",
            ]),
            ("Launch", [
                "Launch: Analytics Suite 2.0 rolled out in APAC on 2026-07-01. At launch it is available through the web and partner channels.",
                "Sales trends after the launch should not be described as caused by the launch without further evidence; this guide makes no causal assertion.",
            ]),
        ],
    },
    {
        "filename": "faq_billing.md", "title": "Billing FAQ", "type": "faq", "product": "Billing", "version": "1.0",
        "effective_date": "2025-01-01",
        "sections": [
            ("Overview", [
                "This FAQ answers common billing questions from customers and account managers. Invoices are issued in the currency of the customer's region.",
                "Account managers can resend an invoice from the Billing console at any time.",
            ]),
            ("Refunds", [
                "Refunds: an order is eligible for a refund within 30 days of the order date. Approved refunds appear on the original payment method within 5 business days.",
                "Partial refunds are allowed. The total of all refunds for an order can never exceed the gross amount of that order.",
            ]),
        ],
    },
    {
        "filename": "release_notes_2026q3.txt", "title": "Release Notes 2026-Q3", "type": "release_notes", "product": "All",
        "version": "2026-Q3", "effective_date": "2026-07-01",
        "sections": [
            ("Overview", [
                "These release notes summarise changes shipped to all products during the third quarter of 2026.",
                "Administrators can review the change log from the workspace settings page.",
            ]),
            ("Q3 Release", [
                "Q3 Release: analytics export was added. Exports are available in CSV format. PDF export is not supported in this release.",
                "Exported files use UTF-8 encoding with a header row and comma separators.",
            ]),
        ],
    },
    {
        "filename": "dd_orders.md", "title": "Data Dictionary: Orders", "type": "data_dictionary", "product": "All",
        "version": "1.0", "effective_date": "2025-01-01",
        "sections": [
            ("Overview", [
                "This data dictionary describes the orders table in the sales dataset and the tables it relates to: customers, products, refunds and fx_rates.",
                "All monetary columns are stored in minor currency units as integers.",
            ]),
            ("Orders", [
                "Orders: order_id is the business key and row_id is the physical key. The orders table has no region column; the region of an order is derived via the customer (orders.customer_id joins customers.customer_id, which carries region_id).",
                "Order dates appear in mixed formats; normalize mixed dates (ISO YYYY-MM-DD and US MM/DD/YYYY) before grouping by quarter. When several rows share an order_id, the earliest row_id wins duplicates and the other rows are ignored.",
            ]),
        ],
    },
    {
        "filename": "core_platform_v1.txt", "title": "Core Platform v1.0 Guide", "type": "product_doc", "product": "Core",
        "version": "1.0", "effective_date": "2025-01-01",
        "sections": [
            ("Overview", [
                "The Core platform provides workspaces, users, roles and audit logging for every InsightPilot customer.",
                "Workspace owners manage roles from the Access page in workspace settings.",
            ]),
            ("Access", [
                "Access: the read-only viewer role cannot change settings. Viewers can open dashboards and reports but cannot edit workspace configuration.",
                "Only workspace owners and administrators can change settings.",
            ]),
        ],
    },
    {
        "filename": "data_quality_policy.md", "title": "Data Quality Policy", "type": "internal_policy", "product": "All",
        "version": "1.0", "effective_date": "2025-01-01",
        "sections": [
            ("Overview", [
                "This policy sets minimum data hygiene rules for any analysis that is shared outside the analytics team.",
                "Analysts document every exclusion and assumption in the report that uses the data.",
            ]),
            ("Data Hygiene", [
                "Data Hygiene: orders whose customer has an unknown region are excluded from regional rankings and separately reported as an unknown-region bucket.",
                "Deduplicate orders before joins so that refunds and customers do not multiply order values.",
            ]),
        ],
    },
    {
        "filename": "channel_guide.txt", "title": "Sales Channel Guide", "type": "product_doc", "product": "All",
        "version": "1.0", "effective_date": "2025-01-01",
        "sections": [
            ("Overview", [
                "This guide explains how orders are attributed to sales channels for reporting.",
                "Each order records exactly one channel at booking time.",
            ]),
            ("Channels", [
                "Channels: InsightPilot orders are booked through three channels: web, direct and partner.",
                "Web orders are self-service purchases, direct orders are booked by the internal sales team and partner orders are booked by authorised resellers.",
            ]),
        ],
    },
]

PRODUCTS = ["Core", "Billing", "Support", "Analytics Suite", "All"]
TOPICS = ["onboarding", "troubleshooting", "security", "exports", "glossary", "renewal", "training", "access",
          "integration", "incident", "usage", "catalog"]
TOPIC_TYPE = {"onboarding": "guide", "troubleshooting": "troubleshooting_guide", "security": "internal_policy",
              "exports": "product_doc", "glossary": "glossary", "renewal": "faq", "training": "training",
              "access": "product_doc", "integration": "product_doc", "incident": "runbook", "usage": "product_doc",
              "catalog": "catalog"}
PRODUCT_DETAIL = {
    "Core": {"console": "workspace settings", "object": "workspace", "owner": "Platform Operations", "unit": "seat"},
    "Billing": {"console": "Billing console", "object": "billing account", "owner": "Finance Operations", "unit": "invoice"},
    "Support": {"console": "support portal", "object": "support queue", "owner": "Customer Support", "unit": "ticket"},
    "Analytics Suite": {"console": "Analytics Suite admin page", "object": "analytics workspace", "owner": "Analytics Product", "unit": "dashboard"},
    "All": {"console": "admin centre", "object": "tenant", "owner": "Enablement", "unit": "user"},
}

TOPIC_TEXT: dict[str, dict[str, list[str]]] = {
    "onboarding": {
        "Overview": [
            "This guide helps new administrators set up {product} for their organisation. It is maintained by {owner} and describes the minimum configuration needed before users are invited.",
            "Onboarding usually takes one working session. The administrator confirms the {object} name, chooses a default region and invites a small pilot group before inviting everyone.",
            "Every new {object} starts with default settings that are safe for evaluation. Administrators should review notification preferences and naming conventions during onboarding.",
        ],
        "Procedure": [
            "Step 1. Open the {console} and confirm that your administrator account is listed as an owner of the {object}.",
            "Step 2. Set the display name, default region and time zone. These values appear on every {unit} created later.",
            "Step 3. Invite a pilot group of three to five users and ask them to complete the first-use checklist.",
            "Step 4. Review the pilot feedback, adjust defaults and then invite the remaining users in batches of no more than fifty.",
        ],
    },
    "troubleshooting": {
        "Overview": [
            "This troubleshooting guide lists the checks {owner} performs when {product} does not behave as expected. Most issues are caused by stale browser sessions, missing permissions or incomplete configuration.",
            "Before opening a ticket, collect the time of the problem, the affected {object} and the exact message shown on screen.",
            "Problems that affect a single user are handled differently from problems that affect the whole {object}.",
        ],
        "Procedure": [
            "Step 1. Ask the user to sign out, clear the browser cache for the site and sign in again.",
            "Step 2. Confirm in the {console} that the user still holds the role required for the action.",
            "Step 3. Check the status page for ongoing maintenance that affects {product}.",
            "Step 4. If the issue persists, open a ticket with the collected details and a screenshot of the message.",
        ],
    },
    "security": {
        "Overview": [
            "This security policy describes how {product} data is protected. It is owned by {owner} together with the security team and is reviewed every year.",
            "All traffic to {product} is encrypted in transit, and stored data is encrypted at rest. Administrators control who can see each {object}.",
            "Security reviews focus on role assignments, inactive accounts and the audit log.",
        ],
        "Procedure": [
            "Step 1. Review the list of administrators in the {console} every quarter and remove accounts that no longer need access.",
            "Step 2. Disable accounts that have not signed in for ninety days.",
            "Step 3. Export the audit log for the quarter and store it in the compliance archive.",
            "Step 4. Report suspected misuse to the security team through the internal security form.",
        ],
    },
    "exports": {
        "Overview": [
            "This document explains how to export data from {product}. Exports let administrators move information into spreadsheets or other approved tools.",
            "Each export contains only the records the requesting user is allowed to see. Large exports are prepared in the background and delivered as a download link.",
            "Exported files should be stored according to the data handling rules of the customer's organisation.",
        ],
        "Procedure": [
            "Step 1. Open the {console} and choose the {object} you want to export.",
            "Step 2. Select the columns and date range to include.",
            "Step 3. Start the export and wait for the notification that the file is ready.",
            "Step 4. Download the file from the link within seven days; expired links must be requested again.",
        ],
    },
    "glossary": {
        "Overview": [
            "This glossary defines common terms used in {product} documentation so that teams describe the same thing in the same way.",
            "A {object} is the top-level container that holds configuration and users for {product}. A {unit} is the basic item that users create or consume.",
            "An administrator is a user who can change configuration. A member is a user who can use features but cannot change configuration.",
        ],
        "Procedure": [
            "Step 1. When writing documentation, use the terms in this glossary exactly as defined.",
            "Step 2. Propose new terms to {owner} with a one-sentence definition and an example.",
            "Step 3. {owner} reviews proposals monthly and publishes accepted terms in the next glossary version.",
        ],
    },
    "renewal": {
        "Overview": [
            "This FAQ explains how {product} subscriptions renew. Subscriptions renew automatically at the end of each term unless the customer changes the renewal setting.",
            "Renewal quotes are prepared by the account team and list the number of {unit}s in use at the time of the quote.",
            "Customers can add capacity during the term; added capacity is aligned to the existing renewal date.",
        ],
        "Procedure": [
            "Step 1. Review current usage in the {console} sixty days before the renewal date.",
            "Step 2. Ask the account team for a renewal quote that reflects the expected number of {unit}s.",
            "Step 3. Approve the quote in the {console} or ask for changes before the renewal date.",
            "Step 4. Keep the signed order form with the customer's procurement records.",
        ],
    },
    "training": {
        "Overview": [
            "This training plan introduces {product} to new team members. It is organised by {owner} and combines short videos, guided exercises and a final review.",
            "The plan is designed for users who will work with {product} every week. Occasional users can complete only the first module.",
            "Trainers track completion in the learning portal and share results with team leads.",
        ],
        "Procedure": [
            "Step 1. Complete the introduction module, which explains the {object} and its main screens.",
            "Step 2. Complete the guided exercise that creates, edits and shares a sample {unit}.",
            "Step 3. Attend a live question session with a trainer from {owner}.",
            "Step 4. Pass the short knowledge check to receive the completion badge.",
        ],
    },
    "access": {
        "Overview": [
            "This document describes roles in {product}. Roles decide what each user can see and change inside a {object}.",
            "The owner role can change every setting, the administrator role can change most settings and the viewer role is read-only.",
            "Access changes take effect the next time the user loads a page.",
        ],
        "Procedure": [
            "Step 1. Open the access page in the {console}.",
            "Step 2. Search for the user and select the new role.",
            "Step 3. Save the change and confirm that the audit log records it.",
            "Step 4. Ask the user to reload the page so that the new role applies.",
        ],
    },
    "integration": {
        "Overview": [
            "This document explains how {product} connects with other approved business systems. Integrations exchange data on a schedule chosen by the administrator.",
            "Each integration uses a dedicated service account so that its activity is visible separately in the audit log.",
            "Integrations can be paused at any time without losing their configuration.",
        ],
        "Procedure": [
            "Step 1. Create a service account for the integration in the {console}.",
            "Step 2. Choose the target system from the list of approved connectors and enter its connection details.",
            "Step 3. Select the sync schedule and run a test sync with a small sample.",
            "Step 4. Review the test results and enable the integration for the whole {object}.",
        ],
    },
    "incident": {
        "Overview": [
            "This runbook explains how {owner} handles service incidents that affect {product}. It focuses on communication and record keeping; severity definitions and response commitments are defined in the support SLA.",
            "Every incident has one coordinator who keeps the timeline, updates the status page and records decisions.",
            "Incidents are closed only after the root cause is understood and follow-up actions are assigned.",
        ],
        "Procedure": [
            "Step 1. Open an incident record and name the coordinator.",
            "Step 2. Post the first status page update describing the affected {object} features.",
            "Step 3. Record actions and decisions in the incident timeline as they happen.",
            "Step 4. Hold a review within five working days and publish the follow-up actions.",
        ],
    },
    "usage": {
        "Overview": [
            "This document explains how to read {product} usage reports. Usage reports show how many {unit}s were active during each month.",
            "Usage data is refreshed once a day. The current day is shown as incomplete until the refresh finishes.",
            "Administrators use usage reports to plan training and renewal discussions.",
        ],
        "Procedure": [
            "Step 1. Open the usage report in the {console}.",
            "Step 2. Choose the month range and, if needed, filter by team.",
            "Step 3. Compare active {unit}s with purchased capacity.",
            "Step 4. Export the report when it needs to be shared with the account team.",
        ],
    },
    "catalog": {
        "Overview": [
            "This catalog lists the editions of {product} and what each edition includes. Editions differ in capacity, support coverage and administration features.",
            "The Starter edition suits small teams, the Standard edition adds administration features and the Enterprise edition adds advanced governance.",
            "Edition changes take effect at the start of the next billing period.",
        ],
        "Procedure": [
            "Step 1. Compare the editions in the {console} catalog page.",
            "Step 2. Ask the account team to confirm that the chosen edition fits the expected number of {unit}s.",
            "Step 3. Request the edition change, which the account team schedules for the next billing period.",
        ],
    },
}


def template_docs() -> list[dict]:
    """48 format-balanced unique template documents (product x topic combinations)."""
    combos = [(p, t) for t in TOPICS for p in PRODUCTS]
    # drop 12 combinations deterministically (one per topic) to keep 48 unique documents
    combos = [c for i, c in enumerate(combos) if i % 5 != (TOPICS.index(c[1]) % 5)]
    assert len(combos) == 48, len(combos)
    fmt_plan = ["pdf"] * 12 + ["html"] * 13 + ["md"] * 11 + ["txt"] * 12
    # interleave formats deterministically
    order = sorted(range(48), key=lambda i: (i * 7) % 48)
    fmts = [""] * 48
    for slot, i in enumerate(order):
        fmts[i] = fmt_plan[slot]
    docs = []
    for i, ((product, topic), fmt) in enumerate(zip(combos, fmts)):
        slug = product.lower().replace(" ", "_")
        d = PRODUCT_DETAIL[product]
        ctx = {"product": product, **d}
        version = ["1.0", "1.1", "1.2", "2.0"][i % 4]
        month = (i % 12) + 1
        year = 2025 if i % 3 else 2026
        if year == 2026 and month > 9:
            month -= 6
        sections = []
        for heading in ("Overview", "Procedure"):
            sections.append((heading, [p.format(**ctx) for p in TOPIC_TEXT[topic][heading]]))
        docs.append({
            "filename": f"{slug}_{topic}.{fmt}",
            "title": f"{product} {topic.capitalize()} {'Guide' if topic not in ('glossary', 'catalog', 'renewal') else {'glossary': 'Glossary', 'catalog': 'Catalog', 'renewal': 'FAQ'}[topic]}",
            "type": TOPIC_TYPE[topic], "product": product, "version": version,
            "effective_date": f"{year}-{month:02d}-01", "sections": sections,
        })
    return docs
