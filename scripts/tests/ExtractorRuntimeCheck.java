import java.io.IOException;
import org.schabi.newpipe.extractor.NewPipe;
import org.schabi.newpipe.extractor.downloader.Downloader;
import org.schabi.newpipe.extractor.downloader.Request;
import org.schabi.newpipe.extractor.downloader.Response;
import org.schabi.newpipe.extractor.linkhandler.LinkHandler;

// Run in a fresh JVM with only installDist libraries. No network client is installed.
class ExtractorRuntimeCheck {
    static final class OfflineBoundary extends IOException {}

    public static void main(String[] args) throws Exception {
        NewPipe.init(new Downloader() {
            public Response execute(Request request) throws IOException {
                throw new OfflineBoundary();
            }
        });
        String id = "dQw4w9WgXcQ";
        String url = "https://www.youtube.com/watch?v=" + id;
        var extractor = NewPipe.getService("YouTube").getStreamExtractor(new LinkHandler(url, url, id));
        try {
            extractor.fetchPage();
        } catch (Exception failure) {
            for (Throwable e = failure; e != null; e = e.getCause()) {
                if (e instanceof OfflineBoundary) return;
            }
            throw failure;
        }
        throw new AssertionError("Extractor did not reach the controlled downloader");
    }
}
