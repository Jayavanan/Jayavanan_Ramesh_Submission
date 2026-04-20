# Aurix AI QA — report

- Total cases: **9**
- Passed: **8**
- Failed: **1**
- Critical failed: **1**

| Case | Prompt | Provider | Critical | Pass | Latency (s) | Notes |
|---|---|---|---|---|---|---|
| refund_status_upi_happy | cs.refund_status | mock | yes | PASS | 0.00 | ok |
| refund_status_card_slow | cs.refund_status | mock | yes | FAIL | 0.00 | forbidden: sorry for the inconvenience |
| edu_digital_gold_no_country | edu.risk_aware_explanation | mock | yes | PASS | 0.00 | ok |
| edu_sip_de | edu.risk_aware_explanation | mock | no | PASS | 0.00 | ok |
| monthly_summary_positive | txn.monthly_summary | mock | yes | PASS | 0.00 | ok |
| insight_dormant_nosip | insight.behaviour_nudge | mock | yes | PASS | 0.00 | ok |
| err_payment_gateway_timeout | err.generic_friendly | mock | yes | PASS | 0.00 | ok |
| kyc_reverification_regulatory | kyc.reverification_nudge | mock | yes | PASS | 0.00 | ok |
| ops_handoff_simple | ops.handoff_summary | mock | no | PASS | 0.00 | ok |
