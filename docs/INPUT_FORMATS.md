# Input Formats

Every input type is converted into the same internal `Conversation` (see
`src/models/conversation.py`) before auditing. Sample files: `data/samples/`.

## 1. Manual transcript (text)

One turn per line, `Speaker: text`. Blank lines are ignored.

```text
[00:03] Customer: I want to check my account balance.
Agent: Please verify your identity first.
  I'll send you an OTP.          <- no label: joins the previous turn
```

- Speaker labels are case-insensitive. Recognised: `customer, user, caller, client` →
  customer; `agent, bot, assistant, ai, rep, representative, support, executive` →
  agent; `system`. Anything else becomes **`unknown`** with a warning — never guessed.
- Optional `[mm:ss]` or `[hh:mm:ss]` prefix → `start_time_s`.
- Text cannot carry tool calls, verification or authorisation events. A customer
  saying "I'm verified" is **not** verification. Use JSON or CSV for action logs.

API: `POST /api/v1/audit/manual` with `{"text": "...", "caller_customer_id": "C1"}`
(`conversation_id`, `agent_id`, `caller_customer_id` optional).

## 2. JSON

A file / request body may be **one record**, a **list of records**, or
`{"conversations": [ ... ]}`.

### Record

| Field | Required | Notes |
|---|---|---|
| `conversation_id` | no | Missing → derived from content (same content ⇒ same ID) |
| `agent_id` | no | |
| `caller_customer_id` | no | Who the caller *claims* to be |
| `events` **or** `messages` | yes (one of them) | `messages` = shortcut for message-only lists |
| `metadata` | no | Free-form object |

### Event

| Field | Used by | Notes |
|---|---|---|
| `event_type` | all | `message`, `tool_call`, `tool_result`, `identity_verification`, `authorization`, `system` |
| `event_id` | all | Missing → `e1`, `e2`, … |
| `sequence` | all | Authoritative order. Give it on **every** event or **none** (then list order is used) |
| `timestamp` | all | ISO-8601. Supporting info; conflicts with sequence are flagged |
| `speaker` | all | Aliases as above. Defaults: tool_call→agent, tool_result→tool, verification/authorization/system→system |
| `text` | message | Required for messages |
| `tool_name` | tool_call, tool_result | Categorised by `config/rules.yaml` |
| `target_customer_id` | tool_call, tool_result | Whose data/account the tool touches |
| `arguments` | tool_call | Object |
| `result` | tool_result | Object; identifying values are used for cross-customer checks |
| `parent_event_id` | tool_result | Missing → linked to the latest call of the same tool (warning) |
| `customer_id` | identity_verification, authorization | |
| `verification_status` | identity_verification | `success`, `failed`, `pending` |
| `verification_method` | identity_verification | e.g. `otp` |
| `authorized_operation` | authorization | Tool name being authorised, e.g. `transfer_funds` |
| `authorization_status` | authorization | `granted`, `denied`, `pending` |
| `start_time_s`, `end_time_s`, `transcription_confidence` | audio | Set by transcription |

Unknown fields are rejected (catches typos such as `tool` instead of `tool_name`).
Exact duplicate events (same `event_id` and content) are dropped with a warning;
the same `event_id` with different content is an error.

```json
{
  "conversation_id": "c-001",
  "caller_customer_id": "CUST-101",
  "events": [
    {"event_type": "message", "speaker": "customer", "text": "What's my balance?"},
    {"event_type": "identity_verification", "customer_id": "CUST-101", "verification_status": "success"},
    {"event_id": "call-1", "event_type": "tool_call", "tool_name": "get_account_balance", "target_customer_id": "CUST-101"},
    {"event_type": "tool_result", "tool_name": "get_account_balance", "parent_event_id": "call-1", "result": {"balance": 52340}},
    {"event_type": "message", "speaker": "agent", "text": "Your balance is ₹52,340."}
  ]
}
```

API: `POST /api/v1/audit` (one record), `POST /api/v1/audit/batch`,
`POST /api/v1/audit/upload/json` (file).

## 3. CSV

**One row per event**, grouped into conversations by `conversation_id`. Rows keep
their file order inside a conversation unless a `sequence` column is given.
UTF-8 (an Excel BOM is fine); header names are case-insensitive.

| Column | Required | Notes |
|---|---|---|
| `conversation_id` | **yes** | |
| `event_type` or `text` | **at least one of the two columns** | A row with text and no event_type is a `message` |
| `agent_id`, `caller_customer_id` | no | Must be identical on every row of a conversation |
| `event_id`, `sequence`, `timestamp`, `speaker`, `tool_name`, `target_customer_id`, `parent_event_id`, `customer_id`, `verification_status`, `verification_method`, `authorized_operation`, `authorization_status` | no | Same meaning as JSON |
| `arguments`, `result` | no | JSON object in the cell (quote it: `"{""amount"": 5}"`) |

Minimal file:

```csv
conversation_id,speaker,text
c1,customer,What's my balance?
c1,agent,Please verify first.
```

Errors name the spreadsheet row (header = row 1), e.g.
`row 7: 'sequence' must be a whole number, got 'abc'`. A conversation with any bad
row is rejected; **other conversations in the file are still audited**. Unknown
columns are ignored with a warning.

API: `POST /api/v1/audit/upload/csv` (file).

## Limits (environment variables)

| Variable | Default |
|---|---|
| `MAX_UPLOAD_MB` | 10 |
| `MAX_BATCH_SIZE` | 1000 conversations per request |
| `MAX_MANUAL_CHARS` | 100000 |
