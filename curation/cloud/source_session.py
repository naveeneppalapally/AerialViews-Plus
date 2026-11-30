"""Bounded source delivery handles in RAM. No credentials, refresh loops or media files."""
import copy
import math
import re
import time
from urllib.parse import urlsplit, parse_qs


class SourceSession:
    def __init__(self, resolver, clock=time.time):
        self.resolver=resolver; self.clock=clock; self.handles={}; self.failed=set(); self.transcripts={}

    def get(self, video_id):
        if not isinstance(video_id,str) or not re.fullmatch(r'[A-Za-z0-9_-]{11}',video_id):
            raise ValueError('Canonical YouTube source identity required')
        now=self.clock()
        if type(now) not in (int,float) or not math.isfinite(now): raise ValueError('Invalid source admission clock')
        if video_id in self.failed:
            raise RuntimeError('SOURCE_METADATA_ADMISSION_FAILED_PREVIOUSLY_PENDING_BATCH')
        reused=video_id in self.handles
        if not reused:
            try:
                video,audio,metadata=self.resolver(video_id)
                if metadata.get('videoId')!=video_id: raise ValueError('Resolved source identity differs')
                metadata=copy.deepcopy(metadata)
                transcript_tracks=metadata.pop('_agentic_transcript_tracks', [])
                if not isinstance(transcript_tracks,list) or len(transcript_tracks)>64:
                    raise ValueError('Bounded ephemeral transcript track list required')
                # Caption URLs are delivery credentials. Keep them only in this
                # process and exclude them from source identity and checkpoints.
                self.transcripts[video_id]=copy.deepcopy(transcript_tracks)
                expiry=now+7200
                explicit=False
                for url in (video,audio):
                    if url is None: continue
                    if not isinstance(url,str) or urlsplit(url).scheme!='https':
                        raise ValueError('Encrypted source delivery handle required')
                    values=parse_qs(urlsplit(url).query).get('expire',[])
                    if values:
                        if len(values)!=1 or not re.fullmatch(r'\d+',values[0]):
                            raise ValueError('Ambiguous delivery-handle expiry')
                        expiry=min(expiry,int(values[0])-120); explicit=True
                if expiry<=now: raise RuntimeError('SOURCE_DELIVERY_HANDLE_EXPIRED_PENDING_NEW_BATCH')
                self.handles[video_id]=(video,audio,copy.deepcopy(metadata),now,expiry,explicit)
            except Exception:
                self.failed.add(video_id)
                raise
        video,audio,metadata,admitted,expiry,explicit=self.handles[video_id]
        if not admitted<=now<expiry:
            raise RuntimeError('SOURCE_SESSION_EXPIRED_REQUIRES_NEW_BATCH_NO_REFRESH_LOOP')
        evidence={'policy':'ONE_METADATA_ADMISSION_PER_SOURCE_PER_BATCH_V1',
            'metadata_calls_this_source':1,'delivery_handle_reused':reused,
            'session_age_seconds':now-admitted,'expires_at':expiry,
            'explicit_url_expiry_observed':explicit,'immutable_source_revision_verified':False}
        # Delivery URLs remain private to this process. Evidence never serializes
        # them, and metadata consumers cannot mutate the cached snapshot.
        return video,audio,copy.deepcopy(metadata),evidence

    def transcript_tracks(self, video_id):
        """Return ephemeral caption handles without adding them to source metadata."""
        if video_id not in self.handles:
            raise RuntimeError('Source must be admitted before transcript access')
        return copy.deepcopy(self.transcripts.get(video_id, []))
