package com.binu.nyangson;

import android.content.Context;
import android.content.Intent;
import android.content.UriPermission;
import android.database.Cursor;
import android.net.Uri;
import android.provider.DocumentsContract;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.security.MessageDigest;
import java.nio.charset.Charset;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;

/**
 * 파일 읽기 (읽기 전용). Android Scoped Storage 현실:
 * 다른 앱이 만든 다운로드 파일(.py/.txt 등)은 권한 선언만으로 못 읽는다
 * (READ_MEDIA_*는 미디어만, MANAGE_EXTERNAL_STORAGE는 과잉 권한이라 안 쓴다).
 * 그래서 사용자가 앱에서 직접 폴더 하나를 골라 읽기 권한을 주는 SAF
 * (ACTION_OPEN_DOCUMENT_TREE)만 쓴다. 자동 권한 부여 없음, 쓰기 권한 없음.
 * 허용 폴더 밖은 경로를 어떻게 써도 닿을 수 없고(SAF 트리 자체가 경계),
 * 그 위에 상대 경로·확장자·크기·민감 파일명 검증을 릴레이와 양쪽으로 건다.
 */
final class FileAccess {

    static final int MAX_READ_BYTES = 128 * 1024;   // 릴레이 본문 상한 256KB 안
    static final int DEFAULT_READ_BYTES = 64 * 1024;
    static final int MAX_LIST = 200;
    static final int MAX_DEPTH = 4;

    static final Set<String> ALLOWED_EXT = new HashSet<>(Arrays.asList(
            "txt", "md", "py", "js", "ts", "java", "kt", "c", "h", "cpp", "hpp",
            "json", "xml", "html", "htm", "css", "sh", "log", "csv", "tsv",
            "yaml", "yml", "toml", "ini", "cfg", "conf", "properties", "gradle",
            "sql", "r", "go", "rs", "php", "rb", "pl", "lua", "srt", "vtt"));

    // 민감 파일명: 부분 문자열 검사(소문자). 확장자가 허용이어도 거부한다.
    static final String[] SENSITIVE = {
            "password", "passwd", "secret", "token", "credential", "private",
            "id_rsa", "id_ed25519", "keystore", ".env", "auth", "cookie",
            "session", "wallet", "seed", "mnemonic", "recovery",
            "비밀번호", "인증서", "공인인증", "복구키", "시드"};

    private FileAccess() {}

    // ---- 순수 검증 (릴레이 _file_check와 같은 규칙) ----

    /** 상대 경로 검증. 통과하면 정규화된 경로, 아니면 예외. */
    static String validateRelPath(String raw, boolean allowEmpty) {
        String p = raw == null ? "" : raw.trim();
        if (p.isEmpty()) {
            if (allowEmpty) return "";
            throw new IllegalArgumentException("file_path_required");
        }
        if (p.length() > 512) throw new IllegalArgumentException("file_path_too_long");
        if (p.startsWith("/") || p.startsWith("\\") || p.contains("\\")
                || p.contains("\0") || p.matches("^[A-Za-z]:.*")
                || p.contains("://")) {
            throw new SecurityException("file_path_escape_blocked: " + p);
        }
        String[] parts = p.split("/");
        if (parts.length > MAX_DEPTH + 1) {
            throw new IllegalArgumentException("file_path_too_deep");
        }
        List<String> clean = new ArrayList<>();
        for (String part : parts) {
            if (part.isEmpty() || part.equals(".")) continue;
            if (part.equals("..")) {
                throw new SecurityException("file_path_escape_blocked: " + p);
            }
            clean.add(part);
        }
        if (clean.isEmpty()) {
            if (allowEmpty) return "";
            throw new IllegalArgumentException("file_path_required");
        }
        return String.join("/", clean);
    }

    static String extensionOf(String name) {
        int dot = name.lastIndexOf('.');
        if (dot <= 0 || dot == name.length() - 1) return "";
        return name.substring(dot + 1).toLowerCase(Locale.ROOT);
    }

    static boolean sensitiveName(String name) {
        String lower = name.toLowerCase(Locale.ROOT);
        for (String s : SENSITIVE) if (lower.contains(s)) return true;
        return false;
    }

    /** 읽기 대상 파일명 검증: 확장자 허용 목록 + 민감명 거부. */
    static void validateReadableName(String name) {
        if (sensitiveName(name)) {
            throw new SecurityException("file_sensitive_name_blocked: " + name);
        }
        if (!ALLOWED_EXT.contains(extensionOf(name))) {
            throw new SecurityException("file_extension_not_allowed: " + name);
        }
    }

    // ---- SAF 폴더 허용 상태 ----

    static Uri treeUri(Context ctx) {
        String s = Config.prefs(ctx).getString("file_tree_uri", "");
        if (s == null || s.isEmpty()) return null;
        Uri uri = Uri.parse(s);
        for (UriPermission perm : ctx.getContentResolver().getPersistedUriPermissions()) {
            if (perm.isReadPermission() && perm.getUri().equals(uri)) return uri;
        }
        return null;  // 사용자가 시스템에서 회수했으면 없는 것으로 본다
    }

    static boolean granted(Context ctx) { return treeUri(ctx) != null; }

    static String grantedLabel(Context ctx) {
        return Config.prefs(ctx).getString("file_tree_label", "");
    }

    static void saveGrant(Context ctx, Uri uri, String label) {
        // 읽기+쓰기. 쓰기는 허용 폴더 안 텍스트 파일로만 제한되고,
        // 삭제는 휴지통 이동만이라 영구 삭제 권한으로 쓰지 않는다.
        ctx.getContentResolver().takePersistableUriPermission(uri,
                Intent.FLAG_GRANT_READ_URI_PERMISSION
                        | Intent.FLAG_GRANT_WRITE_URI_PERMISSION);
        Config.prefs(ctx).edit()
                .putString("file_tree_uri", uri.toString())
                .putString("file_tree_label", label == null ? "" : label)
                .apply();
    }

    static void revoke(Context ctx) {
        Uri uri = treeUri(ctx);
        if (uri != null) {
            try {
                ctx.getContentResolver().releasePersistableUriPermission(uri,
                        Intent.FLAG_GRANT_READ_URI_PERMISSION
                                | Intent.FLAG_GRANT_WRITE_URI_PERMISSION);
            } catch (Exception ignored) {}
        }
        Config.prefs(ctx).edit()
                .remove("file_tree_uri").remove("file_tree_label").apply();
    }

    // ---- 액션 실행 ----

    private static class Entry {
        String docId; String name; String mime; long size; long modified;
        boolean isDir() {
            return DocumentsContract.Document.MIME_TYPE_DIR.equals(mime);
        }
    }

    private static List<Entry> children(Context ctx, Uri tree, String parentDocId)
            throws Exception {
        Uri childrenUri = DocumentsContract.buildChildDocumentsUriUsingTree(
                tree, parentDocId);
        String[] cols = {
                DocumentsContract.Document.COLUMN_DOCUMENT_ID,
                DocumentsContract.Document.COLUMN_DISPLAY_NAME,
                DocumentsContract.Document.COLUMN_MIME_TYPE,
                DocumentsContract.Document.COLUMN_SIZE,
                DocumentsContract.Document.COLUMN_LAST_MODIFIED};
        List<Entry> out = new ArrayList<>();
        try (Cursor c = ctx.getContentResolver().query(childrenUri, cols, null, null, null)) {
            if (c == null) return out;
            while (c.moveToNext()) {
                Entry e = new Entry();
                e.docId = c.getString(0);
                e.name = c.getString(1) == null ? "" : c.getString(1);
                e.mime = c.getString(2) == null ? "" : c.getString(2);
                e.size = c.isNull(3) ? -1 : c.getLong(3);
                e.modified = c.isNull(4) ? 0 : c.getLong(4);
                out.add(e);
            }
        }
        return out;
    }

    /** 상대 경로를 트리 안에서 한 단계씩 내려가 찾는다. 이름 정확 일치만. */
    private static Entry resolve(Context ctx, Uri tree, String relPath) throws Exception {
        String docId = DocumentsContract.getTreeDocumentId(tree);
        if (relPath.isEmpty()) {
            Entry root = new Entry();
            root.docId = docId;
            root.name = grantedLabel(ctx);
            root.mime = DocumentsContract.Document.MIME_TYPE_DIR;
            return root;
        }
        Entry cur = null;
        for (String part : relPath.split("/")) {
            cur = null;
            for (Entry e : children(ctx, tree, docId)) {
                if (part.equals(e.name)) { cur = e; break; }
            }
            if (cur == null) throw new IllegalArgumentException("file_not_found: " + relPath);
            docId = cur.docId;
        }
        return cur;
    }

    static boolean writeGranted(Context ctx) {
        Uri uri = treeUri(ctx);
        if (uri == null) return false;
        for (UriPermission perm : ctx.getContentResolver().getPersistedUriPermissions()) {
            if (perm.isWritePermission() && perm.getUri().equals(uri)) return true;
        }
        return false;
    }

    private static Uri requireWriteTree(Context ctx) {
        Uri tree = requireTree(ctx);
        if (!writeGranted(ctx)) {
            throw new IllegalStateException(
                    "file_folder_write_not_granted: 냥손 앱에서 파일 폴더 허용을 다시 눌러주세요");
        }
        return tree;
    }

    private static Uri requireTree(Context ctx) {
        Uri tree = treeUri(ctx);
        if (tree == null) {
            throw new IllegalStateException(
                    "file_folder_not_granted: 냥손 앱에서 파일 읽기 폴더 허용을 먼저 눌러주세요");
        }
        return tree;
    }

    /** file_list: 이름·크기·수정시각만. 민감명/비허용 확장자는 목록에서도 숨긴다. */
    static JSONObject list(Context ctx, JSONObject step) throws Exception {
        Uri tree = requireTree(ctx);
        String rel = validateRelPath(step.optString("path", ""), true);
        Entry dir = resolve(ctx, tree, rel);
        if (!dir.isDir()) throw new IllegalArgumentException("file_not_a_folder: " + rel);
        JSONArray files = new JSONArray();
        int hidden = 0;
        for (Entry e : children(ctx, tree, dir.docId)) {
            if (files.length() >= MAX_LIST) break;
            if (!e.isDir() && (sensitiveName(e.name)
                    || !ALLOWED_EXT.contains(extensionOf(e.name)))) {
                hidden++;
                continue;
            }
            JSONObject o = new JSONObject();
            o.put("name", e.name);
            o.put("path", rel.isEmpty() ? e.name : rel + "/" + e.name);
            o.put("is_dir", e.isDir());
            if (!e.isDir()) o.put("size", e.size);
            o.put("modified_at", e.modified / 1000);
            files.put(o);
        }
        JSONObject out = new JSONObject();
        out.put("ok", true);
        out.put("folder", grantedLabel(ctx));
        out.put("path", rel);
        out.put("files", files);
        out.put("hidden_count", hidden);
        return out;
    }

    /** file_read: 텍스트만, offset/max_bytes 페이징, UTF-8 우선·깨지면 EUC-KR. */
    static JSONObject read(Context ctx, JSONObject step) throws Exception {
        Uri tree = requireTree(ctx);
        String rel = validateRelPath(step.optString("path", ""), false);
        String name = rel.substring(rel.lastIndexOf('/') + 1);
        validateReadableName(name);
        long offset = Math.max(0, step.optLong("offset", 0));
        int maxBytes = (int) Math.min(Math.max(
                step.optLong("max_bytes", DEFAULT_READ_BYTES), 1), MAX_READ_BYTES);
        Entry e = resolve(ctx, tree, rel);
        if (e.isDir()) throw new IllegalArgumentException("file_is_a_folder: " + rel);
        if (e.size > 16L * 1024 * 1024) {
            throw new IllegalArgumentException("file_too_large: " + e.size);
        }
        Uri docUri = DocumentsContract.buildDocumentUriUsingTree(tree, e.docId);
        ByteArrayOutputStream buf = new ByteArrayOutputStream();
        long total = 0;
        try (InputStream in = ctx.getContentResolver().openInputStream(docUri)) {
            if (in == null) throw new IllegalStateException("file_open_failed: " + rel);
            byte[] chunk = new byte[8192];
            long skipped = 0;
            while (skipped < offset) {
                long n = in.skip(offset - skipped);
                if (n <= 0) break;
                skipped += n;
            }
            int n;
            while (buf.size() < maxBytes
                    && (n = in.read(chunk, 0,
                            Math.min(chunk.length, maxBytes - buf.size()))) > 0) {
                buf.write(chunk, 0, n);
            }
            total = skipped + buf.size();
            // 남은 바이트가 있는지 한 바이트만 더 봐서 truncated를 정확히 한다.
            boolean more = in.read() >= 0;
            byte[] bytes = buf.toByteArray();
            for (byte b : bytes) {
                if (b == 0) throw new SecurityException("file_binary_blocked: " + rel);
            }
            String text = decode(bytes);
            JSONObject out = new JSONObject();
            out.put("ok", true);
            out.put("path", rel);
            out.put("size", e.size);
            out.put("offset", offset);
            out.put("bytes_read", bytes.length);
            out.put("truncated", more);
            if (more) out.put("next_offset", total);
            out.put("text", text);
            return out;
        }
    }

    // ---- 쓰기/탐색기 액션 ----

    private static Entry resolveParent(Context ctx, Uri tree, String rel) throws Exception {
        int slash = rel.lastIndexOf('/');
        String parentRel = slash < 0 ? "" : rel.substring(0, slash);
        Entry parent = resolve(ctx, tree, parentRel);
        if (!parent.isDir()) throw new IllegalArgumentException("file_not_a_folder: " + parentRel);
        return parent;
    }

    private static Entry findChild(Context ctx, Uri tree, Entry parent, String name)
            throws Exception {
        for (Entry e : children(ctx, tree, parent.docId)) {
            if (name.equals(e.name)) return e;
        }
        return null;
    }

    private static void writeBytes(Context ctx, Uri tree, Entry e, byte[] bytes)
            throws Exception {
        Uri docUri = DocumentsContract.buildDocumentUriUsingTree(tree, e.docId);
        try (OutputStream out = ctx.getContentResolver().openOutputStream(docUri, "wt")) {
            if (out == null) throw new IllegalStateException("file_write_open_failed");
            out.write(bytes);
        }
    }

    private static byte[] readAll(Context ctx, Uri tree, Entry e, int cap) throws Exception {
        Uri docUri = DocumentsContract.buildDocumentUriUsingTree(tree, e.docId);
        ByteArrayOutputStream buf = new ByteArrayOutputStream();
        try (InputStream in = ctx.getContentResolver().openInputStream(docUri)) {
            if (in == null) throw new IllegalStateException("file_open_failed");
            byte[] chunk = new byte[8192];
            int n;
            while ((n = in.read(chunk)) > 0) {
                buf.write(chunk, 0, n);
                if (buf.size() > cap) throw new IllegalArgumentException("file_too_large");
            }
        }
        return buf.toByteArray();
    }

    /**
     * file_write: 새 파일은 바로, 기존 파일은 overwrite=true 명시일 때만.
     * 덮어쓰기 전 기존 내용을 <이름>.bak로 백업한다(백업은 읽기 허용 확장자가
     * 아니라 file_read로 못 읽고, 목록에서도 숨겨진다).
     */
    static JSONObject write(Context ctx, JSONObject step) throws Exception {
        Uri tree = requireWriteTree(ctx);
        String rel = validateRelPath(step.optString("path", ""), false);
        String name = rel.substring(rel.lastIndexOf('/') + 1);
        validateReadableName(name);
        String text = step.optString("text", "");
        if (text.indexOf('\0') >= 0) {
            throw new SecurityException("file_binary_blocked: " + rel);
        }
        byte[] bytes = text.getBytes(StandardCharsets.UTF_8);
        if (bytes.length > MAX_READ_BYTES) {
            throw new IllegalArgumentException("file_write_too_large: " + bytes.length);
        }
        Entry parent = resolveParent(ctx, tree, rel);
        Entry existing = findChild(ctx, tree, parent, name);
        boolean overwrite = step.optBoolean("overwrite", false);
        boolean append = step.optBoolean("append", false);
        if (append && existing != null && !existing.isDir()) {
            // 이어쓰기: 기존 내용 뒤에 붙인다. 백업은 만들지 않는다(원본 유지).
            byte[] old = readAll(ctx, tree, existing, 16 * 1024 * 1024);
            byte[] merged = new byte[old.length + bytes.length];
            System.arraycopy(old, 0, merged, 0, old.length);
            System.arraycopy(bytes, 0, merged, old.length, bytes.length);
            writeBytes(ctx, tree, existing, merged);
            JSONObject out = new JSONObject();
            out.put("ok", true);
            out.put("path", rel);
            out.put("bytes_written", bytes.length);
            out.put("created", false);
            out.put("appended", true);
            out.put("size", merged.length);
            return out;
        }
        String backup = null;
        if (existing != null) {
            if (existing.isDir()) throw new IllegalArgumentException("file_is_a_folder: " + rel);
            if (!overwrite) {
                throw new IllegalStateException(
                        "file_exists_needs_overwrite_flag: " + rel);
            }
            byte[] old = readAll(ctx, tree, existing, 16 * 1024 * 1024);
            Entry bak = findChild(ctx, tree, parent, name + ".bak");
            if (bak == null) {
                Uri bakUri = DocumentsContract.createDocument(
                        ctx.getContentResolver(),
                        DocumentsContract.buildDocumentUriUsingTree(tree, parent.docId),
                        "application/octet-stream", name + ".bak");
                if (bakUri == null) throw new IllegalStateException("file_backup_failed");
                bak = new Entry();
                bak.docId = DocumentsContract.getDocumentId(bakUri);
                bak.name = name + ".bak";
            }
            writeBytes(ctx, tree, bak, old);
            backup = rel + ".bak";
            writeBytes(ctx, tree, existing, bytes);
        } else {
            Uri created = DocumentsContract.createDocument(
                    ctx.getContentResolver(),
                    DocumentsContract.buildDocumentUriUsingTree(tree, parent.docId),
                    "text/plain", name);
            if (created == null) throw new IllegalStateException("file_create_failed: " + rel);
            Entry e = new Entry();
            e.docId = DocumentsContract.getDocumentId(created);
            e.name = name;
            // 공급자가 이름을 바꿔 만들었으면(중복 회피) 실제 이름을 보고한다.
            writeBytes(ctx, tree, e, bytes);
        }
        JSONObject out = new JSONObject();
        out.put("ok", true);
        out.put("path", rel);
        out.put("bytes_written", bytes.length);
        out.put("created", existing == null);
        if (backup != null) out.put("backup", backup);
        return out;
    }

    static JSONObject mkdir(Context ctx, JSONObject step) throws Exception {
        Uri tree = requireWriteTree(ctx);
        String rel = validateRelPath(step.optString("path", ""), false);
        String name = rel.substring(rel.lastIndexOf('/') + 1);
        if (sensitiveName(name)) {
            throw new SecurityException("file_sensitive_name_blocked: " + name);
        }
        Entry parent = resolveParent(ctx, tree, rel);
        if (findChild(ctx, tree, parent, name) != null) {
            throw new IllegalStateException("file_exists: " + rel);
        }
        Uri created = DocumentsContract.createDocument(
                ctx.getContentResolver(),
                DocumentsContract.buildDocumentUriUsingTree(tree, parent.docId),
                DocumentsContract.Document.MIME_TYPE_DIR, name);
        if (created == null) throw new IllegalStateException("file_mkdir_failed: " + rel);
        JSONObject out = new JSONObject();
        out.put("ok", true);
        out.put("path", rel);
        out.put("created", true);
        return out;
    }

    /** file_rename: 같은 폴더 안에서만, 새 이름도 같은 가드, 덮어쓰기 없음. */
    static JSONObject rename(Context ctx, JSONObject step) throws Exception {
        Uri tree = requireWriteTree(ctx);
        String rel = validateRelPath(step.optString("path", ""), false);
        String newName = step.optString("new_name", "").trim();
        if (newName.isEmpty() || newName.contains("/") || newName.contains("\\")
                || newName.equals(".") || newName.equals("..")) {
            throw new IllegalArgumentException("bad_file_new_name: " + newName);
        }
        Entry e = resolve(ctx, tree, rel);
        if (!e.isDir()) validateReadableName(newName);
        else if (sensitiveName(newName)) {
            throw new SecurityException("file_sensitive_name_blocked: " + newName);
        }
        Entry parent = resolveParent(ctx, tree, rel);
        if (findChild(ctx, tree, parent, newName) != null) {
            throw new IllegalStateException("file_exists: " + newName);
        }
        Uri docUri = DocumentsContract.buildDocumentUriUsingTree(tree, e.docId);
        Uri renamed = DocumentsContract.renameDocument(
                ctx.getContentResolver(), docUri, newName);
        if (renamed == null) throw new IllegalStateException("file_rename_failed: " + rel);
        int slash = rel.lastIndexOf('/');
        JSONObject out = new JSONObject();
        out.put("ok", true);
        out.put("path", slash < 0 ? newName : rel.substring(0, slash + 1) + newName);
        out.put("old_path", rel);
        return out;
    }

    /**
     * file_delete: 영구 삭제는 하지 않는다. 허용 폴더 안 .nyangson-trash로
     * 옮기는 휴지통 방식이라 되돌릴 수 있고, 위험 가드(삭제 차단)와 충돌하지
     * 않는다. 폴더 삭제는 받지 않는다(파일만).
     */
    static JSONObject deleteToTrash(Context ctx, JSONObject step) throws Exception {
        Uri tree = requireWriteTree(ctx);
        String rel = validateRelPath(step.optString("path", ""), false);
        String name = rel.substring(rel.lastIndexOf('/') + 1);
        validateReadableName(name);
        Entry e = resolve(ctx, tree, rel);
        if (e.isDir()) {
            throw new IllegalArgumentException("file_delete_folder_not_allowed: " + rel);
        }
        Entry root = resolve(ctx, tree, "");
        Entry trash = findChild(ctx, tree, root, ".nyangson-trash");
        if (trash == null) {
            Uri created = DocumentsContract.createDocument(
                    ctx.getContentResolver(),
                    DocumentsContract.buildDocumentUriUsingTree(tree, root.docId),
                    DocumentsContract.Document.MIME_TYPE_DIR, ".nyangson-trash");
            if (created == null) throw new IllegalStateException("file_trash_create_failed");
            trash = new Entry();
            trash.docId = DocumentsContract.getDocumentId(created);
            trash.name = ".nyangson-trash";
            trash.mime = DocumentsContract.Document.MIME_TYPE_DIR;
        }
        Entry parent = resolveParent(ctx, tree, rel);
        String trashName = System.currentTimeMillis() / 1000 + "-" + name;
        Uri docUri = DocumentsContract.buildDocumentUriUsingTree(tree, e.docId);
        Uri parentUri = DocumentsContract.buildDocumentUriUsingTree(tree, parent.docId);
        Uri trashUri = DocumentsContract.buildDocumentUriUsingTree(tree, trash.docId);
        Uri moved = DocumentsContract.moveDocument(
                ctx.getContentResolver(), docUri, parentUri, trashUri);
        if (moved == null) throw new IllegalStateException("file_delete_failed: " + rel);
        try {
            DocumentsContract.renameDocument(ctx.getContentResolver(), moved, trashName);
        } catch (Exception ignored) { trashName = name; }
        JSONObject out = new JSONObject();
        out.put("ok", true);
        out.put("path", rel);
        out.put("trashed_to", ".nyangson-trash/" + trashName);
        out.put("permanent", false);
        return out;
    }

    /** file_stat: 존재·크기·수정시각·(선택)SHA-256. 내용 없이 확인만. */
    static JSONObject stat(Context ctx, JSONObject step) throws Exception {
        Uri tree = requireTree(ctx);
        String rel = validateRelPath(step.optString("path", ""), false);
        String name = rel.substring(rel.lastIndexOf('/') + 1);
        JSONObject out = new JSONObject();
        out.put("ok", true);
        out.put("path", rel);
        Entry e;
        try {
            e = resolve(ctx, tree, rel);
        } catch (IllegalArgumentException notFound) {
            out.put("exists", false);
            return out;
        }
        out.put("exists", true);
        out.put("is_dir", e.isDir());
        out.put("size", e.size);
        out.put("modified_at", e.modified / 1000);
        if (!e.isDir() && step.optBoolean("sha256", false)) {
            validateReadableName(name);
            byte[] data = readAll(ctx, tree, e, 16 * 1024 * 1024);
            byte[] digest = MessageDigest.getInstance("SHA-256").digest(data);
            StringBuilder hex = new StringBuilder();
            for (byte b : digest) hex.append(String.format("%02x", b));
            out.put("sha256", hex.toString());
        }
        return out;
    }

    private static String decode(byte[] bytes) {
        try {
            return StandardCharsets.UTF_8.newDecoder()
                    .onMalformedInput(java.nio.charset.CodingErrorAction.REPORT)
                    .decode(java.nio.ByteBuffer.wrap(bytes)).toString();
        } catch (Exception e) {
            // 오프셋 경계에서 잘린 멀티바이트도 여기로 올 수 있어 EUC-KR로 폴백.
            return new String(bytes, Charset.forName("EUC-KR"));
        }
    }
}
