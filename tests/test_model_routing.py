"""Every model role resolves to the pro model unless an env variable says otherwise."""
import importlib.util
import io
import json
import os
from unittest.mock import patch

from tutor import config
from tutor.ai import DeepSeek,literal_vision
from tutor.conversation import FLASH_MODEL,PRO_MODEL
from tutor.db import Store
from tutor.server import create_app

PRO='deepseek-v4-pro'
ROLES=('DEEPSEEK_MODEL','DEEPSEEK_COORDINATOR_MODEL','DEEPSEEK_FLASH_MODEL','DEEPSEEK_VISION_MODEL')
PIXEL='data:image/png;base64,iVBORw0KGgo='

def fresh_config(monkeypatch,tmp_path,**env):
    """Run config.py as a private module so the imported tutor.config is never mutated."""
    empty=tmp_path/'empty.env';empty.write_text('',encoding='utf-8')
    monkeypatch.setenv('TUTOR_ENV_FILE',str(empty))
    for name in ROLES:monkeypatch.delenv(name,raising=False)
    for name,value in env.items():monkeypatch.setenv(name,value)
    spec=importlib.util.spec_from_file_location('tutor_config_under_test',config.__file__)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module

def names(c):
    return c.MODEL,c.COORDINATOR_MODEL,c.FLASH_MODEL,c.VISION_MODEL

def use(monkeypatch,fresh):
    for name in ('MODEL','COORDINATOR_MODEL','FLASH_MODEL','VISION_MODEL'):monkeypatch.setattr(config,name,getattr(fresh,name))

class Network:
    def __init__(self,result):self.result,self.payloads=result,[]
    def __call__(self,request,timeout=None):
        self.payloads.append(json.loads(request.data))
        return io.BytesIO(json.dumps({'choices':[{'finish_reason':'stop','message':{'content':json.dumps(self.result)}}],'usage':{'prompt_tokens':3,'completion_tokens':2}}).encode())

def test_cleared_environment_routes_all_four_roles_to_pro(monkeypatch,tmp_path):
    assert names(fresh_config(monkeypatch,tmp_path))==(PRO,PRO,PRO,PRO)

def test_blank_values_mean_the_default_not_an_empty_model_name(monkeypatch,tmp_path):
    assert names(fresh_config(monkeypatch,tmp_path,**{name:'' for name in ROLES}))==(PRO,PRO,PRO,PRO)

def test_base_model_override_moves_every_role_and_each_role_overrides_alone(monkeypatch,tmp_path):
    assert names(fresh_config(monkeypatch,tmp_path,DEEPSEEK_MODEL='base'))==('base','base','base','base')
    assert names(fresh_config(monkeypatch,tmp_path,DEEPSEEK_COORDINATOR_MODEL='c'))==(PRO,'c',PRO,PRO)
    assert names(fresh_config(monkeypatch,tmp_path,DEEPSEEK_FLASH_MODEL='f'))==(PRO,PRO,'f',PRO)
    assert names(fresh_config(monkeypatch,tmp_path,DEEPSEEK_MODEL='base',DEEPSEEK_VISION_MODEL='v'))==('base','base','base','v')

def test_env_file_role_override_is_read(monkeypatch,tmp_path):
    fresh=fresh_config(monkeypatch,tmp_path)
    (tmp_path/'empty.env').write_text('DEEPSEEK_VISION_MODEL="from-file"\n',encoding='utf-8')
    try:
        spec=importlib.util.spec_from_file_location('tutor_config_under_test',config.__file__)
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        assert names(module)==(PRO,PRO,PRO,'from-file') and names(fresh)==(PRO,PRO,PRO,PRO)
    finally:os.environ.pop('DEEPSEEK_VISION_MODEL',None)  # load_env wrote it with setdefault

def test_vision_override_applies_to_image_calls_only(monkeypatch,tmp_path):
    use(monkeypatch,fresh_config(monkeypatch,tmp_path,DEEPSEEK_VISION_MODEL='x'))
    st=Store(tmp_path/'data');ai=DeepSeek(st,key='private-test-key');network=Network({'text':'ok'})
    with patch('tutor.ai.urllib.request.urlopen',network):
        ai.complete('with_image','Read.',{},images=[PIXEL])
        ai.complete('text_only','Reply.',{})
        ai.complete('empty_images','Reply.',{},images=[])
    assert [p['model'] for p in network.payloads]==['x',PRO,PRO]
    assert isinstance(network.payloads[0]['messages'][1]['content'],list) and isinstance(network.payloads[1]['messages'][1]['content'],str)
    assert [(r['purpose'],r['model'],r['status']) for r in st.rows('SELECT purpose,model,status FROM ai_calls ORDER BY created,rowid')]==[
        ('with_image','x','ok'),('text_only',PRO,'ok'),('empty_images',PRO,'ok')]

def test_failed_image_call_is_logged_under_the_vision_model(monkeypatch,tmp_path):
    use(monkeypatch,fresh_config(monkeypatch,tmp_path,DEEPSEEK_VISION_MODEL='x'))
    st=Store(tmp_path/'data');ai=DeepSeek(st,key='private-test-key')
    with patch('tutor.ai.urllib.request.urlopen',side_effect=TimeoutError('timed out')):
        try:ai.complete('with_image','Read.',{},images=[PIXEL])
        except Exception as exc:assert type(exc).__name__=='AIUnavailable'
        else:raise AssertionError('expected AIUnavailable')
    assert st.rows('SELECT model,status FROM ai_calls')==[{'model':'x','status':'failed_TimeoutError'}]

def test_explicit_vision_model_wins_and_literal_vision_uses_it(monkeypatch,tmp_path):
    use(monkeypatch,fresh_config(monkeypatch,tmp_path,DEEPSEEK_VISION_MODEL='x'))
    st=Store(tmp_path/'data');ai=DeepSeek(st,key='private-test-key',model='aux',vision_model='eyes')
    network=Network({'transcription':'Let k = y.','uncertain_symbols':[],'regions':[],'readable':True})
    with patch('tutor.ai.urllib.request.urlopen',network):
        assert literal_vision(ai,[PIXEL])['transcription']=='Let k = y.'
    assert (ai.model,ai.vision_model)==('aux','eyes') and network.payloads[0]['model']=='eyes'
    assert st.rows('SELECT purpose,model FROM ai_calls')==[{'purpose':'vision_transcription','model':'eyes'}]

def test_json_retry_of_an_image_call_stays_on_the_vision_model(monkeypatch,tmp_path):
    use(monkeypatch,fresh_config(monkeypatch,tmp_path,DEEPSEEK_VISION_MODEL='x'))
    st=Store(tmp_path/'data');ai=DeepSeek(st,key='private-test-key')
    def reply(content):return io.BytesIO(json.dumps({'choices':[{'finish_reason':'stop','message':{'content':content}}]}).encode())
    with patch('tutor.ai.urllib.request.urlopen',side_effect=[reply('{bad'),reply('{"text":"ok"}')]) as network:
        assert ai.complete('with_image','Read.',{},images=[PIXEL])=={'text':'ok'}
        assert [json.loads(call.args[0].data)['model'] for call in network.call_args_list]==['x','x']
    assert [r['model'] for r in st.rows('SELECT model FROM ai_calls')]==['x','x']

def test_conversation_built_from_a_real_adapter_uses_one_model_for_both_roles(monkeypatch,tmp_path):
    use(monkeypatch,fresh_config(monkeypatch,tmp_path))
    assert FLASH_MODEL==PRO_MODEL==PRO
    app=create_app(tmp_path/'data',DeepSeek(Store(tmp_path/'data'),key='private-test-key'))
    chat=app.state.conversation
    assert isinstance(chat.pro,DeepSeek) and isinstance(chat.flash,DeepSeek)
    assert chat.pro.model==chat.flash.model==PRO
    assert chat.pro.vision_model==chat.flash.vision_model==PRO
    assert app.state.context_uploads.vision is chat.flash and app.state.source_digests.flash is chat.flash

def test_conversation_roles_follow_their_overrides(monkeypatch,tmp_path):
    use(monkeypatch,fresh_config(monkeypatch,tmp_path,DEEPSEEK_COORDINATOR_MODEL='c',DEEPSEEK_FLASH_MODEL='f',DEEPSEEK_VISION_MODEL='v'))
    app=create_app(tmp_path/'data',DeepSeek(Store(tmp_path/'data'),key='private-test-key'))
    chat=app.state.conversation
    assert (chat.pro.model,chat.flash.model,chat.flash.vision_model)==('c','f','v')
