"""Malformed provider JSON never becomes a learner-facing task or decision."""
import contextlib
import http.client
import io
import json
import sqlite3
import urllib.error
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

# Provider failure (category k): every malformed or failed response becomes
# AIUnavailable, is logged exactly once, and is never retried.
def body(raw):
    return io.BytesIO(json.dumps(raw).encode())

def saved_bad_json(st):
    with contextlib.closing(sqlite3.connect(st.keypath)) as c:
        return c.execute("SELECT COUNT(*) FROM keys WHERE item_id LIKE 'invalid_provider_json_%'").fetchone()[0]

def http_error(code):
    return urllib.error.HTTPError('https://api.deepseek.com/chat/completions',code,'refused',{},io.BytesIO(b'{}'))

FAILURES={
    'null_content':(lambda:body({'choices':[{'finish_reason':'stop','message':{'content':None}}]}),'failed_TypeError'),
    'null_message':(lambda:body({'choices':[{'finish_reason':'stop','message':None}]}),'failed_TypeError'),
    'null_choices':(lambda:body({'choices':None}),'failed_TypeError'),
    'empty_choices':(lambda:body({'choices':[]}),'failed_IndexError'),
    'missing_choices':(lambda:body({'error':{'message':'overloaded'}}),'failed_KeyError'),
    'choice_not_object':(lambda:body({'choices':['stop']}),'failed_AttributeError'),
    'top_level_list':(lambda:body([]),'failed_TypeError'),
    'json_array_content':(lambda:response('[1,2]'),'failed_ValueError'),
    'finish_length':(lambda:body({'choices':[{'finish_reason':'length','message':{'content':'{"text":"cut'}}]}),'failed'),
    'http_401':(lambda:http_error(401),'failed_http_401'),
    'http_500':(lambda:http_error(500),'failed_http_500'),
    'timeout':(lambda:TimeoutError('timed out'),'failed_TimeoutError'),
    'url_error':(lambda:urllib.error.URLError('no route'),'failed_URLError'),
    'remote_disconnected':(lambda:http.client.RemoteDisconnected('Remote end closed connection without response'),'failed_RemoteDisconnected'),
    'incomplete_read':(lambda:http.client.IncompleteRead(b'{"cho'),'failed_IncompleteRead'),
    'connection_reset':(lambda:ConnectionResetError('reset'),'failed_ConnectionResetError'),
}

@pytest.mark.parametrize('name',sorted(FAILURES))
def test_provider_failure_is_unavailable_logged_once_and_not_retried(tmp_path,name):
    make,status=FAILURES[name]
    st=Store(tmp_path);ai=DeepSeek(st,key='private-test-key')
    with patch('tutor.ai.urllib.request.urlopen',side_effect=[make()]) as network:
        with pytest.raises(AIUnavailable):ai.complete('test','Return notation.',{})
        assert network.call_count==1
    rows=st.rows('SELECT purpose,model,status,input_tokens,output_tokens FROM ai_calls')
    assert rows==[{'purpose':'test','model':ai.model,'status':status,'input_tokens':0,'output_tokens':0}]
    assert saved_bad_json(st)==0

def test_rejected_key_names_the_cause_and_other_failures_do_not(tmp_path):
    st=Store(tmp_path);ai=DeepSeek(st,key='private-test-key')
    with patch('tutor.ai.urllib.request.urlopen',side_effect=[http_error(401),http_error(500)]):
        with pytest.raises(AIUnavailable,match='rejected'):ai.complete('test','Return notation.',{})
        with pytest.raises(AIUnavailable) as other:ai.complete('test','Return notation.',{})
    assert 'rejected' not in str(other.value) and 'private-test-key' not in str(other.value)

def test_null_usage_does_not_turn_a_valid_response_into_a_failure(tmp_path):
    st=Store(tmp_path);ai=DeepSeek(st,key='private-test-key')
    ok=body({'choices':[{'finish_reason':'stop','message':{'content':'{"text":"fine"}'}}],'usage':None})
    with patch('tutor.ai.urllib.request.urlopen',side_effect=[ok]):
        assert ai.complete('test','Return notation.',{})=={'text':'fine'}
    assert st.rows('SELECT status,input_tokens,output_tokens FROM ai_calls')==[{'status':'ok','input_tokens':0,'output_tokens':0}]

def test_unconfigured_adapter_makes_no_request_and_logs_nothing(tmp_path):
    st=Store(tmp_path);ai=DeepSeek(st,key='')
    with patch('tutor.ai.urllib.request.urlopen') as network:
        with pytest.raises(AIUnavailable):ai.complete('test','Return notation.',{})
        assert network.call_count==0
    assert st.rows('SELECT id FROM ai_calls')==[]

def test_only_invalid_json_is_retried_and_kept_for_inspection(tmp_path):
    st=Store(tmp_path);ai=DeepSeek(st,key='private-test-key')
    with patch('tutor.ai.urllib.request.urlopen',side_effect=[response('{bad'),http_error(500)]) as network:
        with pytest.raises(AIUnavailable):ai.complete('test','Return notation.',{})
        assert network.call_count==2
    assert [r['status'] for r in st.rows('SELECT status FROM ai_calls ORDER BY created,rowid')]==['failed_JSONDecodeError','failed_http_500']
    assert saved_bad_json(st)==1
