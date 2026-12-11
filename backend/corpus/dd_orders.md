# Data Dictionary: Orders

_Type: data_dictionary | Product: All | Version: 1.0 | Effective: 2025-01-01_

## Overview

This data dictionary describes the orders table in the sales dataset and the tables it relates to: customers, products, refunds and fx_rates.

All monetary columns are stored in minor currency units as integers.

## Orders

Orders: order_id is the business key and row_id is the physical key. The orders table has no region column; the region of an order is derived via the customer (orders.customer_id joins customers.customer_id, which carries region_id).

Order dates appear in mixed formats; normalize mixed dates (ISO YYYY-MM-DD and US MM/DD/YYYY) before grouping by quarter. When several rows share an order_id, the earliest row_id wins duplicates and the other rows are ignored.
