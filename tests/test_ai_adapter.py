"""Malformed provider JSON never becomes a learner-facing task or decision."""
import io
import json
from unittest.mock import patch

import pytest

from tutor.ai import AIUnavailable,DeepSeek
from tutor.db import Store

def response(content):
    return io.BytesIO(json.dumps({'choices':[{'finish_reason':'stop','message':{'content':content}}],'usage':{'prompt_tokens':10,'completion_tokens':10}}).encode())

def test_json_syntax_retry_requests_a_new_response_without_inventing_a_repair(tmp_path):
    st=Store(tmp_path);ai=DeepSeek(st,key='private-test-key')
    with patch('tutor.ai.urllib.request.urlopen',side_effect=[response(r'{"text":"\(badly escaped delimiter\)"}'),response(json.dumps({'text':r'$f(x)$'}))]) as network:
        assert ai.complete('test','Return notation.',{})=={'text':'$f(x)$'}
        assert network.call_count==2
    assert [r['status'] for r in st.rows('SELECT status FROM ai_calls ORDER BY created')]==['failed_JSONDecodeError','ok']

def test_repeated_bad_json_stops_after_one_retry(tmp_path):
    st=Store(tmp_path);ai=DeepSeek(st,key='private-test-key')
    with patch('tutor.ai.urllib.request.urlopen',side_effect=[response('{bad'),response('{bad')]) as network:
        with pytest.raises(AIUnavailable):ai.complete('test','Return notation.',{})
        assert network.call_count==2
    assert len(st.rows('SELECT * FROM ai_calls'))==2
