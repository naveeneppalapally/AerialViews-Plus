"""Supported metadata inventories only. No scraping or audiovisual retrieval."""
import json
import urllib.parse
import urllib.request


class YouTubeMetadata:
    def __init__(self, api_key, timeout=20):
        self.api_key, self.timeout = api_key, timeout

    def get(self, endpoint, **params):
        query = urllib.parse.urlencode({**params, 'key': self.api_key})
        request = urllib.request.Request('https://www.googleapis.com/youtube/v3/' + endpoint + '?' + query)
        # Do not log requests/URLs containing keys; no retry multiplication.
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            return json.load(response)

    def uploads(self, channel_id, max_pages=20, page_token=None):
        channel = self.get('channels', part='contentDetails,snippet', id=channel_id)['items'][0]
        playlist = channel['contentDetails']['relatedPlaylists']['uploads']
        return self.playlist(playlist, max_pages, page_token, {'creator_id': channel_id,
                              'creator_name': channel['snippet']['title'], 'route': 'creator_uploads'})

    def playlist(self, playlist_id, max_pages=20, page_token=None, lineage=None):
        for _ in range(max_pages):
            result = self.get('playlistItems', part='snippet,contentDetails', playlistId=playlist_id,
                              maxResults=50, **({'pageToken': page_token} if page_token else {}))
            ids = [i['contentDetails']['videoId'] for i in result.get('items', [])]
            metadata = self.get('videos', part='snippet,contentDetails', id=','.join(ids)) if ids else {'items': []}
            page_token = result.get('nextPageToken')
            yield {'items': metadata['items'], 'next_page_token': page_token,
                   'lineage': {**(lineage or {'route': 'public_playlist'}), 'playlist_id': playlist_id}}
            if not page_token:
                break


def import_metadata(state, pages, arm):
    """Keep actual channel attribution; playlist owner is not presumed filmmaker.

    API metadata stays outside approved source records until provenance/access review.
    Refresh/delete metadata under the provider's current data-retention requirements.
    """
    count = 0
    for page in pages:
        for item in page['items']:
            state.enqueue('PROVENANCE_REVIEW', {'video_id': item['id'], 'metadata': item,
                          'lineage': page['lineage'], 'arm': arm})
            count += 1
        state.enqueue('DISCOVERY_CURSOR', {'arm': arm, 'next_page_token': page['next_page_token']})
    return count
