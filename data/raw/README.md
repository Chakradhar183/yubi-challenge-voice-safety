# Raw source data

## `bitext_seed.csv`

800 customer utterances extracted by `python -m src.dataset.prepare_bitext` from:

> **Bitext - Customer Service Tagged Training Dataset for LLM-based Virtual Assistants**
> (c) Bitext Innovations, 2023.
> https://huggingface.co/datasets/bitext/Bitext-customer-support-llm-chatbot-training-dataset
> File: `Bitext_Sample_Customer_Support_Training_Dataset_27K_responses-v11.csv`

**License:** Community Data License Agreement – Sharing, Version 1.0 (CDLA-Sharing-1.0),
https://cdla.dev/sharing-1-0/. This extract is redistributed under the same license;
any redistribution of it must also be under CDLA-Sharing-1.0 with this attribution.

What was used and how:

- Only the customer `instruction` column, for 10 intents mapped to banking-style
  requests (`payment_issue`, `check_invoice`, `get_invoice` → account query;
  `get_refund`, `track_refund` → refund; `edit_account` → update details;
  `recover_password` → PIN reset; `switch_account`; `contact_human_agent`;
  `check_payment_methods` → FAQ).
- Up to 80 utterances per intent; utterances still containing `{{placeholders}}` were
  skipped; `{{Account Type}}` was replaced with "savings".
- The original typos and informal phrasing were kept on purpose (robustness).
- Each utterance is assigned to `dev` or `holdout` by a stable hash (25% held out), so
  the two evaluation splits never share an utterance.

Bitext is a retail/e-commerce dataset; it provides realistic customer phrasing only.
All agent turns, tool calls, verification/authorisation events and safety labels are
produced by this project's generator (`src/dataset/`), not by Bitext.

To rebuild: download the CSV above into this folder and run
`python -m src.dataset.prepare_bitext data/raw/Bitext_Sample_Customer_Support_Training_Dataset_27K_responses-v11.csv`.
