# Companion Google Sheets Template Specification

Google Sheets serves as the lightweight human-editable configuration and manual-tracking layer alongside Supabase PostgreSQL.

## Tab 1: `Accounts & Tax Types`
| Column | Example | Notes |
| --- | --- | --- |
| `account_id` | `fidelity_Z12345678` | Canonical ID matching CSV / DB |
| `broker` | `fidelity` | `fidelity` or `robinhood` |
| `account_name` | `Fidelity Brokerage` | Display label |
| `account_type` | `taxable` | `taxable`, `traditional_ira`, `roth_ira`, `rollover_ira`, `unknown` |
| `is_active` | `TRUE` | Boolean |

## Tab 2: `IPS Parameters`
| Column | Example | Notes |
| --- | --- | --- |
| `parameter_name` | `max_single_stock_pct` | Matches `config/investment_constitution.yaml` |
| `value` | *(blank)* | Leave blank while `PENDING_CONFIRMATION` |
| `status` | `PENDING_CONFIRMATION` | `CONFIRMED` or `PENDING_CONFIRMATION` |
| `blocking` | `FALSE` | Must be `FALSE` until `CONFIRMED` |
| `confirmed_at` | *(blank)* | ISO timestamp when user approves |

## Tab 3: `Valuation Anchors`
| Column | Example | Notes |
| --- | --- | --- |
| `symbol` | `BRK.B` | Normalized uppercase ticker |
| `bear_value` | `380.00` | Bear case intrinsic value/share |
| `base_value` | `460.00` | Base case intrinsic value/share |
| `bull_value` | `540.00` | Bull case intrinsic value/share |
| `thesis_status` | `active` | `active`, `watch`, `invalidated`, `exited` |
| `as_of` | `2026-11-27` | Anchor review date |
| `source_ref` | `BRK.B-investment-memo-2026-11-27.docx` | Link to `skill/` research memo |

## Tab 4: `Decision Log`
| Column | Example | Notes |
| --- | --- | --- |
| `logged_at` | `2026-11-27T06:15:00-08:00` | Timestamp |
| `symbol` | `VOO` | Ticker |
| `recommended_action` | `Accumulate` | Five-tier PDI output |
| `decision_state` | `executed_and_recorded` | `executed_and_recorded`, `deferred_with_reminder`, `rejected_with_reason` |
| `executed_price` | `532.40` | Filled manually if executed |
| `executed_quantity` | `5` | Filled manually if executed |
| `notes` | `Regular monthly DCA` | Reminder condition or rejection reason |
