package com.naveen.avtest.client;

import android.content.*;
import android.content.pm.ApplicationInfo;
import android.content.pm.PackageManager;
import android.database.Cursor;
import android.net.Uri;
import android.os.*;
import android.os.Process;
import android.system.ErrnoException;
import android.system.Os;
import android.system.OsConstants;

import java.io.IOException;
import java.util.ArrayList;
import java.util.Objects;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;
import tv.projectivy.plugin.wallpaperprovider.api.IWallpaperProviderService;
import tv.projectivy.plugin.wallpaperprovider.api.Wallpaper;

/** Emulator-only independent caller, built twice under different unprivileged UIDs. */
public final class LauncherProbe extends ContentProvider {
    private static final String TARGET = "com.naveen.aerialviewsplus.debug";
    private static final String SERVICE =
            "com.neilturner.aerialviews.services.projectivy.WallpaperProviderService";

    @Override public Bundle call(String method, String arg, Bundle extras) {
        Context ctx = Objects.requireNonNull(getContext());
        PackageManager pm = ctx.getPackageManager();
        try {
            ApplicationInfo target = pm.getApplicationInfo(TARGET, 0);
            if (Binder.getCallingUid() != target.uid || (target.flags & ApplicationInfo.FLAG_TEST_ONLY) == 0
                    || pm.checkSignatures(target.uid, Process.myUid()) != PackageManager.SIGNATURE_MATCH) {
                throw new SecurityException("Fixture target only");
            }
        } catch (PackageManager.NameNotFoundException e) {
            throw new IllegalStateException("Fixture target not installed", e);
        }
        // Make subsequent calls using this client's identity, not the test driver's.
        long identity = Binder.clearCallingIdentity();
        try {
            Bundle result = new Bundle();
            result.putInt("uid", Process.myUid());
            if (method.equals("wallpapers")) {
                result.putStringArrayList("uris", wallpapers(ctx));
                return result;
            }
            if (!method.equals("read") && !method.equals("write")) throw new IllegalArgumentException("Unknown operation");
            Uri uri = Uri.parse(Objects.requireNonNull(arg));
            if (!"content".equals(uri.getScheme()) || !(TARGET + ".projectivy.apple").equals(uri.getAuthority())
                    || !uri.getPath().startsWith("/itunes-assets/")) throw new IllegalArgumentException("Not a fixture movie");
            try (ParcelFileDescriptor fd = Objects.requireNonNull(ctx.getContentResolver()
                    .openFileDescriptor(uri, method.equals("read") ? "r" : "rw"))) {
                if (method.equals("read")) {
                    result.putByteArray("start", bytes(fd, 0));
                    result.putByteArray("seek", bytes(fd, Objects.requireNonNull(extras).getLong("offset")));
                }
                result.putString("status", "opened");
            } catch (SecurityException denied) {
                result.putString("status", "denied");
            } catch (IOException | ErrnoException notReadable) {
                result.putString("status", "io-failed");
            }
            return result;
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IllegalStateException("Interrupted", e);
        } catch (RemoteException e) {
            throw new IllegalStateException("Binder transaction failed", e);
        } finally {
            Binder.restoreCallingIdentity(identity);
        }
    }

    private static byte[] bytes(ParcelFileDescriptor fd, long offset) throws ErrnoException, IOException {
        byte[] bytes = new byte[16];
        if (Os.lseek(fd.getFileDescriptor(), offset, OsConstants.SEEK_SET) != offset
                || Os.read(fd.getFileDescriptor(), bytes, 0, bytes.length) != bytes.length) {
            throw new IOException("Short fixture read or seek");
        }
        return bytes;
    }

    private static ArrayList<String> wallpapers(Context ctx) throws RemoteException, InterruptedException {
        CountDownLatch ready = new CountDownLatch(1);
        AtomicReference<IBinder> service = new AtomicReference<>();
        ServiceConnection connection = new ServiceConnection() {
            @Override public void onServiceConnected(ComponentName name, IBinder binder) {
                service.set(binder);
                ready.countDown();
            }
            @Override public void onServiceDisconnected(ComponentName name) { }
        };
        if (!ctx.bindService(new Intent().setClassName(TARGET, SERVICE), connection, Context.BIND_AUTO_CREATE)) {
            throw new IllegalStateException("Real wallpaper service unavailable");
        }
        try {
            if (!ready.await(15, TimeUnit.SECONDS) || service.get() == null || service.get() instanceof Binder) {
                throw new IllegalStateException("Expected a remote Binder");
            }
            ArrayList<String> result = new ArrayList<>();
            for (Wallpaper wallpaper : IWallpaperProviderService.Stub.asInterface(service.get()).getWallpapers(null)) {
                result.add(wallpaper.getUri());
            }
            return result;
        } finally {
            ctx.unbindService(connection);
        }
    }

    @Override public boolean onCreate() { return true; }
    @Override public String getType(Uri uri) { return null; }
    @Override public Cursor query(Uri uri, String[] p, String s, String[] a, String sort) { throw new UnsupportedOperationException(); }
    @Override public Uri insert(Uri uri, ContentValues v) { throw new UnsupportedOperationException(); }
    @Override public int update(Uri uri, ContentValues v, String s, String[] a) { throw new UnsupportedOperationException(); }
    @Override public int delete(Uri uri, String s, String[] a) { throw new UnsupportedOperationException(); }
}
