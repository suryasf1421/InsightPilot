# Data Quality Policy

_Type: internal_policy | Product: All | Version: 1.0 | Effective: 2025-01-01_

## Overview

This policy sets minimum data hygiene rules for any analysis that is shared outside the analytics team.

Analysts document every exclusion and assumption in the report that uses the data.

## Data Hygiene

Data Hygiene: orders whose customer has an unknown region are excluded from regional rankings and separately reported as an unknown-region bucket.

Deduplicate orders before joins so that refunds and customers do not multiply order values.
