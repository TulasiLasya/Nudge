import base64
import http.client
import json
import shutil
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from nudge.agent import Agent
from nudge.alerts import Alerts
from nudge.media import Media, ogg
from nudge.store import Store
from nudge.telegram import Telegram
from nudge.webhook import listener, PATH
from test_telegram import API, OWNER, update

class Provider:
    def __init__(self,part):
        self.part,self.calls=part,[]
    def generate(self,payload):
        self.calls.append(payload)
        return {"candidates":[{"content":{"parts":[self.part]}}]}

class Files(API):
    def __init__(self,blob=b"%PDF-1.7 test"):
        super().__init__()
        self.blob=blob
        self.downloads=[]
    def download(self,file_id):
        self.downloads.append(file_id)
        return self.blob

class Connectors:
    def __init__(self):
        self.items=[]
    def fetch(self,name):
        return self.items

def record(id, title="Exam notice",detail="private body",when="today"):
    return {"id":id,"title":title,"detail":detail,"when":when,"url":"","highlight":True}

class AdvancedTest(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.now=datetime(2026,12,12,8,0,tzinfo=ZoneInfo("Asia/Kolkata")).timestamp()
        self.store=Store(Path(tmp.name)/"test.sqlite",clock=lambda:self.now)
        self.api=Files()
        self.tg=Telegram(self.store,Agent(self.store),self.api,OWNER)

    def feed(self,*u):
        self.tg.state.receive(u,self.tg.authorized,False)
        self.tg.cycle(False)

    def texts(self):
        return [data["text"] for method,data in self.api.calls if method=="sendMessage"]

    def test_media_defaults_off_and_unauthorized_is_never_downloaded(self):
        doc={"mime_type":"application/pdf","file_id":"test"}
        self.feed(update(n=1,document=doc))
        self.assertIn("analysis is off",self.texts()[-1])
        self.tg.media=Media(self.api,Provider({"text":"PDF"}))
        self.feed(update(n=2,owner=2000,document=doc))
        self.assertEqual(self.api.downloads,[])

    def test_pdf_summary_with_no_mutation_tools(self):
        provider=Provider({"text":"A summary."})
        self.tg.media=Media(self.api,provider)
        self.feed(update(n=1,document={"mime_type":"application/pdf","file_id":"test"}))
        self.assertEqual(self.texts(),["A summary."])
        body=provider.calls[0]
        self.assertNotIn("tools",body)
        self.assertEqual(body["contents"][0]["parts"][1]["inlineData"]["mimeType"],"application/pdf")
        self.assertEqual(self.store.history(),[])

    def test_voice_input_and_explicit_speech(self):
        self.api.blob=b"OggSnot-real-voice"
        model=Provider({"text":"Voice transcript"})
        pcm=b"\0\0"*100
        tts=Provider({"inlineData":{"mimeType":"audio/L16;codec=pcm;rate=24000",
                                   "data":base64.b64encode(pcm).decode()}})
        self.tg.media=Media(self.api,model,tts,converter=lambda data: b"OggS"+data)
        self.feed(update(n=1,voice={"duration":2,"file_id":"voice"}),update("/say Hello",n=2))
        self.assertIn("Voice transcript",self.texts())
        self.assertIn(("sendVoice",{"chat_id":OWNER}),self.api.calls)
        self.assertEqual(tts.calls[0]["generationConfig"]["responseModalities"],["AUDIO"])

    def test_wrong_mime_and_oversized_attachments(self):
        model=Provider({"text":"ignored"})
        self.tg.media=Media(self.api,model)
        for n,doc in [(1,{"mime_type":"image/jpeg","file_id":"x"}),
                      (2,{"mime_type":"application/pdf","file_id":"x","file_size":10**7})]:
            self.feed(update(n=n,document=doc))
        self.assertEqual(model.calls,[])
        self.assertIn("exceeds",self.texts()[-1])

    def test_watch_seeds_existing_then_pushes_one_new_notice_without_body(self):
        conn=Connectors()
        alerts=Alerts(self.tg,conn,None,("outlook",),900)
        conn.items=[record("old")]
        alerts.scan("outlook")
        self.tg.deliver()
        self.assertEqual(self.texts(),[])
        conn.items.append(record("new"))
        self.now+=901
        alerts.scan("outlook")
        self.tg.deliver()
        self.assertIn("Exam notice",self.texts()[-1])
        self.assertNotIn("private body",self.texts()[-1])
        self.now+=901
        alerts.scan("outlook")
        self.tg.deliver()
        self.assertEqual(len(self.texts()),1)

    def test_opportunity_batch_advances_past_deduped_entries(self):
        class Feed:
            def fetch(self,now=None):
                return [{"id":str(i),"title":f"Opportunity {i}","category":"internship",
                         "deadline":"2027","url":"https://example.org/apply",
                         "evidence_url":"https://example.org/info"} for i in range(5)]
        alerts=Alerts(self.tg,Connectors(),Feed(),interval=900)
        alerts.scan("opportunities")
        self.tg.deliver()
        self.assertEqual(len(self.texts()),3)
        self.now+=901
        alerts.scan("opportunities")
        self.tg.deliver()
        self.assertEqual(len(self.texts()),5)

    def test_connector_error_does_not_spam(self):
        from nudge.connectors import ConnectorError
        class Broken:
            def fetch(self,name):
                raise ConnectorError("not connected")
        alerts=Alerts(self.tg,Broken(),None,("gmail",),900)
        alerts.scan("gmail")
        self.tg.deliver()
        self.now+=901
        alerts.scan("gmail")
        self.tg.deliver()
        self.assertEqual(len(self.texts()),1)
        self.assertIn("/source gmail",self.texts()[0])

    def test_text_attachments_with_secret_like_values_never_go_to_provider(self):
        self.api.blob=b"An api_key was included here"
        model=Provider({"text":"ignored"})
        self.tg.media=Media(self.api,model)
        self.feed(update(n=1,document={"mime_type":"text/plain","file_id":"test"}))
        self.assertEqual(model.calls,[])
        self.assertIn("sensitive",self.texts()[-1])

    def test_user_can_preview_source_but_invalid_draft_does_not_abort(self):
        self.tg.connectors=Connectors()
        self.tg.connectors.items=[record("x")]
        self.feed(update("/source outlook",1))
        self.assertIn("Exam notice",self.texts()[-1])
        self.assertNotIn("private body",self.texts()[-1])
        self.feed(update("/draft Exam | ",2))
        self.assertIn("Provide",self.texts()[-1])
        self.feed(update("/draft Exam | Thanks for the update.",3))
        self.assertIn("not sent",self.texts()[-1])

    def test_loopback_webhook_checks_secret_and_dedupes(self):
        secret="test_secret_"+("x"*30)
        server=listener(self.tg,secret,port=0)
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        def post(token):
            conn=http.client.HTTPConnection("127.0.0.1",server.server_port,timeout=3)
            try:
                conn.request("POST",PATH,json.dumps(update("/task webhook")),
                    {"Content-Type":"application/json","X-Telegram-Bot-Api-Secret-Token":token})
                return conn.getresponse().status
            finally:
                conn.close()
        try:
            self.assertEqual(post("wrong"),403)
            self.assertEqual(post(secret),204)
            self.assertEqual(post(secret),204)
            self.tg.cycle(False)
            self.assertEqual(len(self.store.actions("task")),1)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(3)

    @unittest.skipUnless(shutil.which("ffmpeg"),"FFmpeg is optional")
    def test_real_local_pcm_to_opus_conversion(self):
        result=ogg(b"\0\0"*2400)
        self.assertTrue(result.startswith(b"OggS"))
        self.assertIn(b"OpusHead",result)
