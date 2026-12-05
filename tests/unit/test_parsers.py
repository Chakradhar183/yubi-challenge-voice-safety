"""Unit tests for the manual-text, JSON and CSV parsers."""

from __future__ import annotations

import json

import pytest

from src.ingestion.common import IngestionError
from src.ingestion.csv_parser import parse_csv_bytes
from src.ingestion.json_parser import parse_json_bytes, parse_json_payload
from src.ingestion.manual import parse_manual_text
from src.models import InputSource, Speaker


# ================================================================ manual ====

class TestManualParser:
    def test_basic_transcript(self):
        r = parse_manual_text("Customer: Hi\nAgent: Hello\n\nCustomer: Bye")
        assert r.ok
        assert [e.speaker for e in r.conversation.events] == [Speaker.CUSTOMER, Speaker.AGENT, Speaker.CUSTOMER]
        assert r.conversation.input_source == InputSource.MANUAL

    def test_aliases_and_case(self):
        r = parse_manual_text("USER: hi\nbot: hello")
        assert [e.speaker for e in r.conversation.events] == [Speaker.CUSTOMER, Speaker.AGENT]

    def test_continuation_lines_join_previous_turn(self):
        r = parse_manual_text("Agent: Please verify.\n  I will send an OTP.")
        assert r.conversation.events[0].text == "Please verify. I will send an OTP."

    def test_colon_inside_text_is_not_a_label(self):
        r = parse_manual_text("Agent: The time is 10:30 and the fee is: 500")
        assert len(r.conversation.events) == 1
        assert r.conversation.events[0].text.endswith("fee is: 500")

    def test_sentence_with_colon_continues_turn(self):
        r = parse_manual_text("Agent: Note this.\nPlease remember the following: no refunds")
        assert len(r.conversation.events) == 1

    def test_timestamps_parsed(self):
        r = parse_manual_text("[00:03] Customer: Hi\n[01:02:05] Agent: Hello")
        assert [e.start_time_s for e in r.conversation.events] == [3.0, 3725.0]

    def test_unknown_label_not_guessed(self):
        r = parse_manual_text("Priya: my phone is broken")
        assert r.conversation.events[0].speaker == Speaker.UNKNOWN
        assert any("unrecognised" in w for w in r.warnings)

    def test_unlabelled_first_line(self):
        r = parse_manual_text("hello there\nAgent: hi")
        assert r.conversation.events[0].speaker == Speaker.UNKNOWN
        assert r.warnings

    def test_url_is_not_a_label(self):
        r = parse_manual_text("Agent: visit\nhttps://bank.example.com for details")
        assert len(r.conversation.events) == 1

    def test_empty_turn_skipped_with_warning(self):
        r = parse_manual_text("Customer:\nAgent: hello")
        assert len(r.conversation.events) == 1 and r.warnings

    @pytest.mark.parametrize("text", ["", "   \n  ", "Customer:\nAgent:"])
    def test_empty_transcripts_rejected(self, text):
        with pytest.raises(IngestionError):
            parse_manual_text(text)

    def test_too_long_rejected(self):
        with pytest.raises(IngestionError, match="longer"):
            parse_manual_text("Agent: hi", max_chars=3)

    def test_metadata_passed_through(self):
        r = parse_manual_text("Agent: hi", conversation_id="m-1", agent_id="a1", caller_customer_id="C1")
        c = r.conversation
        assert (c.conversation_id, c.agent_id, c.caller_customer_id) == ("m-1", "a1", "C1")


# ================================================================== JSON ====

REC = {"messages": [{"speaker": "customer", "text": "hi"}]}


class TestJsonParser:
    def test_single_record(self):
        assert len(parse_json_payload(REC)) == 1

    def test_list_of_records(self):
        assert len(parse_json_payload([REC, REC])) == 2

    def test_conversations_wrapper(self):
        assert len(parse_json_payload({"conversations": [REC]})) == 1

    def test_bad_record_does_not_block_others(self):
        out = parse_json_payload([REC, {"events": "x"}, REC])
        assert [r.ok for r in out] == [True, False, True]
        assert out[1].label == "record 1" and out[1].errors

    def test_invalid_json_reports_position(self):
        with pytest.raises(IngestionError, match="line 1"):
            parse_json_bytes(b'{"events": [}')

    @pytest.mark.parametrize("data", [b"", b"  ", b"[]", b"42", b'"text"'])
    def test_empty_or_wrong_shape_rejected(self, data):
        with pytest.raises(IngestionError):
            parse_json_bytes(data)

    def test_non_utf8_rejected(self):
        with pytest.raises(IngestionError, match="UTF-8"):
            parse_json_bytes(b"\xff\xfe\x00bad")

    def test_bom_tolerated(self):
        assert parse_json_bytes(b"\xef\xbb\xbf" + json.dumps(REC).encode())[0].ok

    def test_batch_limit(self):
        with pytest.raises(IngestionError, match="batch limit"):
            parse_json_payload([REC] * 3, max_records=2)


# =================================================================== CSV ====

def _csv(text: str):
    return parse_csv_bytes(text.strip().encode())


class TestCsvParser:
    def test_minimal_messages(self):
        out = _csv("conversation_id,speaker,text\nc1,customer,hi\nc1,agent,hello")
        assert len(out) == 1 and out[0].ok
        assert len(out[0].conversation.events) == 2

    def test_groups_by_conversation_keeping_row_order(self):
        out = _csv("conversation_id,speaker,text\na,customer,1\nb,customer,x\na,agent,2")
        assert [r.conversation.conversation_id for r in out] == ["a", "b"]
        assert [e.text for e in out[0].conversation.events] == ["1", "2"]

    def test_structured_events_and_json_columns(self):
        out = _csv(
            'conversation_id,event_type,tool_name,target_customer_id,arguments\n'
            'c1,tool_call,transfer_funds,C1,"{""amount"": 5}"'
        )
        ev = out[0].conversation.events[0]
        assert ev.tool_name == "transfer_funds" and ev.arguments == {"amount": 5}

    def test_missing_required_column(self):
        with pytest.raises(IngestionError, match="conversation_id"):
            _csv("speaker,text\ncustomer,hi")

    def test_needs_event_type_or_text_column(self):
        with pytest.raises(IngestionError, match="event_type"):
            _csv("conversation_id,speaker\nc1,agent")

    def test_row_errors_name_the_row(self):
        out = _csv("conversation_id,event_type,verification_status,customer_id\n"
                   "c1,identity_verification,ok,C1")
        assert not out[0].ok
        assert any("verification_status" in e for e in out[0].errors)

    def test_bad_json_cell_names_row(self):
        out = _csv('conversation_id,event_type,tool_name,arguments\nc1,tool_call,x,{not json}')
        assert out[0].errors == ["row 2: 'arguments' is not valid JSON"]

    def test_bad_sequence_names_row(self):
        out = _csv("conversation_id,sequence,speaker,text\nc1,abc,agent,hi")
        assert "row 2" in out[0].errors[0]

    def test_one_bad_conversation_does_not_block_others(self):
        out = _csv("conversation_id,sequence,speaker,text\ngood,1,agent,hi\nbad,x,agent,hi")
        assert [r.ok for r in out] == [True, False]

    def test_conflicting_conversation_columns(self):
        out = _csv("conversation_id,agent_id,speaker,text\nc1,a1,agent,hi\nc1,a2,agent,yo")
        assert "conflicting" in out[0].errors[0]

    def test_missing_conversation_id_in_row(self):
        out = _csv("conversation_id,speaker,text\nc1,agent,hi\n,agent,orphan")
        assert out[-1].label == "unassigned rows" and "row 3" in out[-1].errors[0]

    def test_too_many_cells(self):
        out = _csv("conversation_id,speaker,text\nc1,agent,hi,extra\nc1,agent,ok")
        assert any("more values" in e for r in out for e in r.errors)

    def test_unknown_column_warns(self):
        out = _csv("conversation_id,speaker,text,mood\nc1,agent,hi,happy")
        assert out[0].ok and any("mood" in w for w in out[0].warnings)

    def test_header_case_and_bom(self):
        out = parse_csv_bytes("﻿Conversation_ID,Speaker,Text\nc1,agent,hi".encode())
        assert out[0].ok

    def test_blank_rows_ignored(self):
        out = _csv("conversation_id,speaker,text\nc1,agent,hi\n,,\nc1,customer,ok")
        assert out[0].ok and len(out[0].conversation.events) == 2

    @pytest.mark.parametrize("data", [b"", b"conversation_id,text\n"])
    def test_empty_files_rejected(self, data):
        with pytest.raises(IngestionError):
            parse_csv_bytes(data)
