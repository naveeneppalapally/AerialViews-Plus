"""Transcript requests use admitted ephemeral caption handles only."""
import unittest
from curation.cloud.agentic_review_runtime import private_tool_call
from curation.cloud.agentic_review_runtime import canonical_sha


class Handles:
    def get(self, video_id):
        return ('video-handle','audio-handle',{'videoId':video_id}, {})

    def transcript_tracks(self, video_id):
        return [{'language':'en','ext':'vtt','url':'https://www.youtube.com/caption?secret=x',
            'track_kind':'AUTOMATIC'}]


class AgenticCaptionRuntimeTest(unittest.TestCase):
    def test_transcript_calls_never_route_caption_urls_to_the_media_decoder(self):
        source={'videoId':'3ao0MWDfOSM','revision_sha256':'a'*64,'start_ms':0,'end_ms':40000}
        request={'source':source,'request_id':'b'*64,'kind':'TRANSCRIPT','start_ms':0,'end_ms':20000,
            'language':'en','approval':False}
        media_calls=[];caption_calls=[]
        call=private_tool_call(source,canonical_sha({'videoId':source['videoId']}),Handles(),
            lambda *args:media_calls.append(args),
            transcript_tool=lambda req,tracks:caption_calls.append((req,tracks)) or {
                'source':source,'request_id':req['request_id'],'approval':False})
        result=call(request)
        self.assertEqual(media_calls,[])
        self.assertEqual(caption_calls[0][1][0]['track_kind'],'AUTOMATIC')
        self.assertNotIn('secret',str(result))

    def test_missing_transcript_adapter_is_retryable_not_silence(self):
        source={'videoId':'3ao0MWDfOSM','revision_sha256':'a'*64,'start_ms':0,'end_ms':40000}
        request={'source':source,'request_id':'b'*64,'kind':'TRANSCRIPT','start_ms':0,'end_ms':20000,
            'language':'en','approval':False}
        call=private_tool_call(source,canonical_sha({'videoId':source['videoId']}),Handles(),lambda *args:None)
        with self.assertRaisesRegex(RuntimeError,'TRANSCRIPT_TOOL_UNAVAILABLE'):
            call(request)


if __name__=='__main__':unittest.main()
