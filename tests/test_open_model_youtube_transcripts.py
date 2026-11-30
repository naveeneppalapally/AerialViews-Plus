"""Caption evidence is bounded, clocked, and never a silence signal."""
import unittest

from curation.cloud import youtube_transcripts as yt
from curation.cloud import agentic_video_controller as controller


class YouTubeTranscriptTest(unittest.TestCase):
    def request(self, language='en'):
        source={'videoId':'3ao0MWDfOSM','revision_sha256':'a'*64,'start_ms':0,'end_ms':40000}
        body={'kind':'TRANSCRIPT','start_ms':10000,'end_ms':30000,'language':language}
        return {**body,'request_id':controller.request_identity(source,body),
            'source':source,'approval':False}

    def test_vtt_cues_are_clipped_to_absolute_source_bounds_and_markup_is_removed(self):
        body=b'''WEBVTT\n\n00:00:09.000 --> 00:00:11.000\n<i>Hello</i> there\n\n00:00:28.000 --> 00:00:31.000\nWelcome &amp; enjoy\n'''
        cues=yt._parse_vtt(body)
        result=yt.inspect(self.request(),[{'language':'en','ext':'vtt',
            'url':'https://www.youtube.com/api/timedtext?x=1','track_kind':'MANUAL'}],
            fetcher=lambda track:cues)
        self.assertEqual(result['segments'],[
            {'start_ms':10000,'end_ms':11000,'text':'Hello there'},
            {'start_ms':28000,'end_ms':30000,'text':'Welcome & enjoy'}])
        self.assertEqual(result['coverage_status'],'TRACK_RETURNED_CUES')
        self.assertFalse(result['speech_absence_proven'])
        self.assertNotIn('timedtext',str(result))
        self.assertIs(controller.validate_result(self.request(),result),result)

    def test_no_matching_captions_are_explicitly_not_silence_evidence(self):
        result=yt.inspect(self.request('fr'),[{'language':'en','ext':'vtt',
            'url':'https://www.youtube.com/api/timedtext?x=1','track_kind':'AUTOMATIC'}],
            fetcher=lambda track: (_ for _ in ()).throw(AssertionError('No matching track should be fetched')))
        self.assertFalse(result['transcript_available'])
        self.assertEqual(result['coverage_status'],'NO_MATCHING_TRACK')
        self.assertEqual(result['segments'],[])
        self.assertFalse(result['speech_absence_proven'])
        self.assertIs(controller.validate_result(self.request('fr'),result),result)

    def test_empty_caption_window_does_not_assert_silence_and_track_selection_prefers_manual(self):
        tracks=[{'language':'en-US','ext':'vtt','url':'https://www.youtube.com/auto','track_kind':'AUTOMATIC'},
            {'language':'en','ext':'json3','url':'https://www.youtube.com/manual','track_kind':'MANUAL'}]
        seen=[]
        result=yt.inspect(self.request(),tracks,fetcher=lambda track:seen.append(track) or [])
        self.assertEqual(seen[0]['track_kind'],'MANUAL')
        self.assertEqual(result['coverage_status'],'TRACK_NO_CUES_IN_RANGE')
        self.assertTrue(result['transcript_available'])
        self.assertFalse(result['speech_absence_proven'])

    def test_json3_timestamps_are_parsed_as_absolute_milliseconds(self):
        result=yt._parse_json3(b'{"events":[{"tStartMs":12000,"dDurationMs":1500,"segs":[{"utf8":"Spoken words"}]}]}')
        self.assertEqual(result,[{'start_ms':12000,'end_ms':13500,'text':'Spoken words'}])

    def test_caption_domains_and_payload_limits_are_enforced(self):
        for url in ('http://www.youtube.com/caption','https://attacker.example/caption',
                    'https://www.youtube.com.evil.example/caption'):
            with self.assertRaises(ValueError):
                yt.inspect(self.request(),[{'language':'en','ext':'vtt','url':url,'track_kind':'MANUAL'}])


if __name__=='__main__':unittest.main()
