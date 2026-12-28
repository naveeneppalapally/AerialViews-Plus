// Synthetic metadata only. The runner puts this JVM in a fresh Linux network namespace.
// No URL is dereferenced: every request must match an explicitly supported fixture endpoint.
import java.io.IOException;
import java.net.*;
import java.nio.file.*;
import java.security.MessageDigest;
import java.util.*;
import javax.net.ssl.SSLHandshakeException;
import org.schabi.newpipe.extractor.NewPipe;
import org.schabi.newpipe.extractor.downloader.*;
import org.schabi.newpipe.extractor.linkhandler.LinkHandler;
import com.neilturner.aerialviews.youtube.core.YouTubeFailureClassifier;
import com.neilturner.aerialviews.youtube.core.YouTubeStreamSelectionCore;

public final class ExtractorComparison {
    static final String ID = "Fixture0001";
    static final String WATCH = "https://www.youtube.com/watch?v=" + ID;
    static final String CASES = "formats hls-only progressive video-only audio-only hdr unsupported empty missing-id malformed private deleted region age bot dns tls connect timeout";
    static String format(int itag, String mime, int height, int width, String codec) {
        return "{\"itag\":" + itag + ",\"url\":\"https://media.invalid/fixture?itag=" + itag
            + "\",\"mimeType\":\"" + mime + "; codecs=\\\"" + codec + "\\\"\",\"height\":" + height
            + ",\"width\":" + width + ",\"bitrate\":18000000,\"audioSampleRate\":\"48000\",\"fps\":30}";
    }

    static final class Fixture extends Downloader {
        final String mode;
        int calls;
        boolean unexpected;
        Fixture(String mode) { this.mode = mode; }

        @Override public Response execute(Request req) throws IOException {
            URI u = URI.create(req.url());
            if (++calls > 12 || !Set.of("www.youtube.com", "youtubei.googleapis.com").contains(u.getHost()))
                throw unknown();
            String result;
            switch (u.getPath()) {
                case "/youtubei/v1/visitor_id" -> result = "{\"responseContext\":{\"visitorData\":\"unused-fixture-value\"}}";
                case "/sw.js_data" -> result = "[[null,null,[[[" + "null,".repeat(16) + "\"2.20251201\"]]]]]";
                case "/youtubei/v1/next" -> result = "{\"contents\":{\"twoColumnWatchNextResults\":{}},\"responseContext\":{}}";
                case "/youtubei/v1/player" -> {
                    if (mode.equals("dns")) throw new UnknownHostException("fixture.invalid");
                    if (mode.equals("tls")) throw new SSLHandshakeException("fixture");
                    if (mode.equals("connect")) throw new ConnectException("fixture");
                    if (mode.equals("timeout")) throw new SocketTimeoutException("fixture");
                    String play = switch (mode) {
                        case "bot" -> "\"status\":\"LOGIN_REQUIRED\",\"reason\":\"Confirm you are not a bot\"";
                        case "private" -> "\"status\":\"LOGIN_REQUIRED\",\"reason\":\"Sign in\",\"messages\":[\"private video\"]";
                        case "age" -> "\"status\":\"LOGIN_REQUIRED\",\"reason\":\"inappropriate for some users\"";
                        case "region" -> "\"status\":\"UNPLAYABLE\",\"reason\":\"unavailable in this country\"";
                        case "deleted" -> "\"status\":\"ERROR\",\"reason\":\"This video has been removed by the uploader\"";
                        default -> "\"status\":\"OK\"";
                    };
                    String streams = mode.equals("empty") ? "\"formats\":[],\"adaptiveFormats\":[]" :
                        "\"formats\":[" + format(22,"video/mp4",720,1280,"avc1.64001f") + "],\"adaptiveFormats\":[" +
                        format(137,"video/mp4",1080,1920,"avc1.640028") + "," + format(315,"video/webm",2160,3840,"vp9") + "," +
                        format(337,"video/webm",2160,3840,"vp9.2") + "," + format(140,"audio/mp4",0,0,"mp4a.40.2") +
                        "],\"hlsManifestUrl\":\"https://fixture.invalid/stream.m3u8\"";
                    streams = switch (mode) {
                        case "hls-only" -> "\"hlsManifestUrl\":\"https://fixture.invalid/live.m3u8\"";
                        case "progressive" -> "\"formats\":[" + format(22,"video/mp4",720,1280,"avc1.64001f") + "]";
                        case "video-only" -> "\"adaptiveFormats\":[" + format(137,"video/mp4",1080,1920,"avc1.640028") + "]";
                        case "audio-only" -> "\"adaptiveFormats\":[" + format(140,"audio/mp4",0,0,"mp4a.40.2") + "]";
                        case "hdr" -> "\"adaptiveFormats\":[" + format(315,"video/webm",2160,3840,"vp09.02.51.10") + "]";
                        case "unsupported" -> "\"adaptiveFormats\":[" + format(99999,"video/unknown",4320,7680,"unknown") + "]";
                        default -> streams;
                    };
                    result = "{\"playabilityStatus\":{" + play + "},\"videoDetails\":{\"videoId\":\"" +
                        (mode.equals("missing-id") ? "" : ID) + "\",\"lengthSeconds\":\"180\"},\"streamingData\":{" + streams + "}}";
                    if (mode.equals("malformed")) result = "{\"videoDetails\":".repeat(8);
                }
                default -> throw unknown();
            }
            return new Response(200, "OK", Map.of("Content-Type", List.of("application/json")), result, req.url());
        }
        IOException unknown() { unexpected = true; return new IOException("unmapped fixture endpoint"); }
    }

    public static void main(String[] ignored) throws Exception {
        Path jar = Path.of(NewPipe.class.getProtectionDomain().getCodeSource().getLocation().toURI());
        System.out.println("loaded\t" + HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(Files.readAllBytes(jar))));
        for (String mode : CASES.split(" ")) {
            var f = new Fixture(mode);
            NewPipe.init(f);
            String outcome;
            try {
                var e = NewPipe.getService("YouTube").getStreamExtractor(new LinkHandler(WATCH, WATCH, ID));
                e.fetchPage();
                var video=e.getVideoOnlyStreams(); var audio=e.getAudioStreams(); var mixed=e.getVideoStreams();
                var core = YouTubeStreamSelectionCore.INSTANCE;
                var preferred = core.selectBestAudioStream(audio);
                var heights = video.stream().map(v -> v.getHeight()).sorted().toList();
                long hdr = video.stream().filter(v -> core.isHdrStream(v)).count();
                outcome = "parsed:" + mixed.size() + ":" + heights + ":" + hdr + ":" +
                    (preferred == null ? 0 : preferred.getItag()) + ":" + !e.getHlsUrl().isEmpty();
                if (mode.equals("formats")) {
                    // Fork surface behavior on real parsed streams, with synthetic manifest alternative.
                    for (var surface : YouTubeStreamSelectionCore.PlaybackSurface.values()) {
                        var d = core.selectBestStream(mixed, video, audio, "https://fixture.invalid/dash",
                            e.getHlsUrl(), 1080, surface.getPreferVideoOnly(), surface.getAllowAdaptiveManifests(),
                            surface.getPreferAdaptiveManifests(), surface.getPreferManifests(), false, false,
                            (family,s) -> YouTubeStreamSelectionCore.DecoderSupport.UNKNOWN, message -> kotlin.Unit.INSTANCE);
                        outcome += ":" + (d == null ? "none" : d.isDashManifest() ? "dash" : d.isHlsManifest() ? "hls" : d.getSelectedHeight());
                    }
                }
            } catch (Exception e) {
                outcome = "error:" + YouTubeFailureClassifier.INSTANCE.classifyThrowable(e).name();
            }
            if (f.calls == 0 || f.unexpected) throw new AssertionError("unexpected fixture boundary: " + mode);
            System.out.println(mode + "\t" + outcome);
        }
        for (int status : new int[]{403,429,410}) {
            System.out.println("media-" + status + "\t" + YouTubeFailureClassifier.INSTANCE.classifyMediaProbeFailure(status, null, false).name());
        }
    }
}
