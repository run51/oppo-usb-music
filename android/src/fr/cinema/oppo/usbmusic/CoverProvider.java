package fr.cinema.oppo.usbmusic;

import android.content.ContentProvider;
import android.content.ContentValues;
import android.database.Cursor;
import android.net.Uri;
import android.os.Binder;
import android.os.ParcelFileDescriptor;

import java.io.File;
import java.io.FileNotFoundException;
import java.io.FileOutputStream;
import java.io.IOException;
import java.util.List;

/**
 * Covers and station logos for the car: a content:// address Android Auto can open (it has no certificate for the server).
 * content://fr.cinema.oppo.usbmusic.autocovers/cover/&lt;album id&gt; and /logo/&lt;station id&gt;. Read only; only the callers of
 * AutoCallers may open them. The files are copies kept in the app's cache.
 */
public class CoverProvider extends ContentProvider {
    static final String AUTHORITY = "fr.cinema.oppo.usbmusic.autocovers";
    private static final int MAX_FILES = 400;

    @Override public boolean onCreate() { return true; }

    private File dir() {
        File d = new File(getContext().getCacheDir(), "auto-covers");
        d.mkdirs();
        return d;
    }

    private void checkCaller() {
        int uid = Binder.getCallingUid();
        String pkg = getCallingPackage();
        String[] pkgs = getContext().getPackageManager().getPackagesForUid(uid);
        if (uid == android.os.Process.myUid()) return;
        if (pkg == null || !AutoCallers.allowed(pkg, uid, pkgs, getContext().getPackageName(), android.os.Process.myUid(), android.os.Process.SYSTEM_UID))
            throw new SecurityException("caller not allowed");
    }

    @Override public ParcelFileDescriptor openFile(Uri uri, String mode) throws FileNotFoundException {
        if (!"r".equals(mode)) throw new SecurityException("read only");
        checkCaller();
        List<String> p = uri.getPathSegments();
        if (p.size() != 2) throw new FileNotFoundException("bad path");
        String kind = p.get(0), id = p.get(1);
        String path;
        if ("cover".equals(kind) && RemotePaths.validId(id)) path = "/api/cover/" + id + "?s=300";
        else if ("logo".equals(kind) && RadioQueue.validStationId(id)) path = "/r/v1/radio/logo/" + id;
        else throw new FileNotFoundException("bad id");
        File f = new File(dir(), kind + "-" + id);
        if (!f.isFile() || f.length() == 0) {
            byte[] b = AutoCovers.bytes(getContext(), path);
            if (b == null || b.length == 0) throw new FileNotFoundException("no picture");
            String[] have = dir().list();
            if (have != null && have.length > MAX_FILES) for (File old : dir().listFiles()) old.delete();
            File tmp = new File(f.getPath() + ".tmp" + Thread.currentThread().getId());
            try (FileOutputStream o = new FileOutputStream(tmp)) {
                o.write(b);
            } catch (IOException e) {
                tmp.delete();
                throw new FileNotFoundException("write: " + e.getMessage());
            }
            if (!tmp.renameTo(f)) { tmp.delete(); if (!f.isFile()) throw new FileNotFoundException("rename"); }
        }
        return ParcelFileDescriptor.open(f, ParcelFileDescriptor.MODE_READ_ONLY);
    }

    @Override public String getType(Uri uri) { return "image/*"; }
    @Override public Cursor query(Uri uri, String[] projection, String selection, String[] selectionArgs, String sortOrder) { return null; }
    @Override public Uri insert(Uri uri, ContentValues values) { throw new UnsupportedOperationException(); }
    @Override public int delete(Uri uri, String selection, String[] selectionArgs) { return 0; }
    @Override public int update(Uri uri, ContentValues values, String selection, String[] selectionArgs) { return 0; }
}
