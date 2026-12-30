package tech.finux.frozenai;

import java.io.File;
import java.io.FileOutputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.security.GeneralSecurityException;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.Base64;
import java.util.HashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import javax.crypto.AEADBadTagException;
import javax.crypto.Cipher;
import javax.crypto.spec.GCMParameterSpec;
import javax.crypto.spec.SecretKeySpec;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/** The user's encrypted vault, in the same file format as frozen_ai/vault.py
 *  (scrypt -> AES-256-GCM), so it can be copied between PC and phone. */
public final class Vault {
    public static class VaultException extends Exception {
        public VaultException(String m) { super(m); }
    }
    public static final class WrongPassphrase extends VaultException {
        public WrongPassphrase() { super("That passphrase doesn't open this vault. Check it and try again."); }
    }

    public static final int N = 1 << 15, N_LIGHT = 1 << 14, MAX_HISTORY = 400;
    private static final byte[] AAD = "frozen-ai-vault".getBytes(StandardCharsets.US_ASCII);
    private static final SecureRandom RNG = new SecureRandom();

    public final String user;
    public final File path;
    private final byte[] key, salt;
    private final int n;
    public JSONObject data;

    private Vault(String user, File path, byte[] key, byte[] salt, int n, JSONObject data) {
        this.user = user; this.path = path; this.key = key; this.salt = salt; this.n = n; this.data = data;
    }

    public static File pathFor(File home, String user) {
        try {
            byte[] h = MessageDigest.getInstance("SHA-256").digest(user.getBytes(StandardCharsets.UTF_8));
            StringBuilder sb = new StringBuilder();
            for (int i = 0; i < 8; i++) sb.append(String.format(Locale.ROOT, "%02x", h[i]));
            return new File(new File(home, "vaults"), sb + ".vault");
        } catch (GeneralSecurityException e) { throw new IllegalStateException(e); }
    }

    static double now() { return System.currentTimeMillis() / 1000.0; }

    private static byte[] derive(String pass, byte[] salt, int n) throws GeneralSecurityException {
        return Scrypt.derive(pass.getBytes(StandardCharsets.UTF_8), salt, n, 8, 1, 32);
    }

    public static Vault create(File home, String user, String pass, boolean light) throws Exception {
        File p = pathFor(home, user);
        if (p.exists()) throw new VaultException("A vault for " + user + " already exists.");
        if (pass.length() < 8) throw new VaultException("Use a passphrase of at least 8 characters.");
        int n = light ? N_LIGHT : N;
        byte[] salt = new byte[16];
        RNG.nextBytes(salt);
        JSONObject d = new JSONObject();
        d.put("user", user);
        d.put("facts", new JSONArray());
        d.put("history", new JSONArray());
        JSONObject s = new JSONObject();
        s.put("share", false);
        s.put("learn", true);
        d.put("settings", s);
        d.put("created", now());
        Vault v = new Vault(user, p, derive(pass, salt, n), salt, n, d);
        v.save();
        return v;
    }

    public static Vault open(File home, String user, String pass) throws Exception {
        File p = pathFor(home, user);
        if (!p.exists()) throw new VaultException("No vault for " + user + " yet.");
        JSONObject env = new JSONObject(new String(Files.readAllBytes(p.toPath()), StandardCharsets.UTF_8));
        if (env.optInt("v") != 1) throw new VaultException("This vault is from a newer Frozen AI. Update the app.");
        byte[] salt = Base64.getDecoder().decode(env.getString("salt"));
        int n = env.getInt("n");
        byte[] key = derive(pass, salt, n);
        byte[] plain;
        try {
            Cipher c = Cipher.getInstance("AES/GCM/NoPadding");
            c.init(Cipher.DECRYPT_MODE, new SecretKeySpec(key, "AES"),
                    new GCMParameterSpec(128, Base64.getDecoder().decode(env.getString("nonce"))));
            c.updateAAD(AAD);
            plain = c.doFinal(Base64.getDecoder().decode(env.getString("ct")));
        } catch (AEADBadTagException e) {
            throw new WrongPassphrase();
        }
        JSONObject d = new JSONObject(new String(plain, StandardCharsets.UTF_8));
        if (!user.equals(d.optString("user"))) throw new VaultException("This vault belongs to someone else.");
        return new Vault(user, p, key, salt, n, d);
    }

    public static boolean exists(File home, String user) { return pathFor(home, user).exists(); }

    public synchronized void save() throws Exception {
        byte[] nonce = new byte[12];
        RNG.nextBytes(nonce);
        Cipher c = Cipher.getInstance("AES/GCM/NoPadding");
        c.init(Cipher.ENCRYPT_MODE, new SecretKeySpec(key, "AES"), new GCMParameterSpec(128, nonce));
        c.updateAAD(AAD);
        byte[] ct = c.doFinal(data.toString().getBytes(StandardCharsets.UTF_8));
        JSONObject env = new JSONObject();
        env.put("v", 1); env.put("kdf", "scrypt"); env.put("n", n); env.put("r", 8); env.put("p", 1);
        Base64.Encoder b64 = Base64.getEncoder();
        env.put("salt", b64.encodeToString(salt));
        env.put("nonce", b64.encodeToString(nonce));
        env.put("ct", b64.encodeToString(ct));
        File dir = path.getParentFile();
        if (!dir.exists() && !dir.mkdirs()) throw new VaultException("Can't make the vault folder.");
        File tmp = File.createTempFile(".vault-", ".tmp", dir);   // atomic: a crash never leaves half a vault
        try (FileOutputStream o = new FileOutputStream(tmp)) {
            o.write(env.toString().getBytes(StandardCharsets.UTF_8));
            o.getFD().sync();
        }
        if (!tmp.renameTo(path)) {
            tmp.delete();
            throw new VaultException("Couldn't save the vault.");
        }
    }

    // ------------------------------------------------------------ learning
    public JSONArray facts() { return data.optJSONArray("facts"); }
    JSONArray history() { return data.optJSONArray("history"); }

    public synchronized JSONObject teach(String text, String source) throws Exception {
        text = text.trim().replaceAll("\\s+", " ");
        if (text.isEmpty()) throw new VaultException("Nothing to remember.");
        JSONArray f = facts();
        for (int i = 0; i < f.length(); i++)
            if (f.getJSONObject(i).getString("text").equalsIgnoreCase(text)) return f.getJSONObject(i);
        byte[] id = new byte[4];
        RNG.nextBytes(id);
        StringBuilder sb = new StringBuilder();
        for (byte x : id) sb.append(String.format(Locale.ROOT, "%02x", x));
        JSONObject fact = new JSONObject();
        fact.put("id", sb.toString()); fact.put("text", text); fact.put("source", source); fact.put("ts", now());
        f.put(fact);
        save();
        return fact;
    }

    public synchronized int forget(String identOrText) throws Exception {
        String k = identOrText.trim().toLowerCase(Locale.ROOT);
        JSONArray f = facts(), keep = new JSONArray();
        for (int i = 0; i < f.length(); i++) {
            JSONObject o = f.getJSONObject(i);
            if (!o.getString("id").equals(k) && !o.getString("text").toLowerCase(Locale.ROOT).contains(k)) keep.put(o);
        }
        int removed = f.length() - keep.length();
        if (removed > 0) { data.put("facts", keep); save(); }
        return removed;
    }

    public synchronized void addTurn(String role, String content) throws Exception {
        if (!data.optJSONObject("settings").optBoolean("learn", true)) return;
        JSONArray h = history();
        JSONObject t = new JSONObject();
        t.put("role", role); t.put("content", content); t.put("ts", now());
        h.put(t);
        if (h.length() > MAX_HISTORY) {
            JSONArray cut = new JSONArray();
            for (int i = h.length() - MAX_HISTORY; i < h.length(); i++) cut.put(h.get(i));
            data.put("history", cut);
        }
        save();
    }

    /** Facts and past turns most related to the query: {"kind","text"} maps. */
    public List<String[]> recall(String query, int k) throws JSONException {
        List<String[]> items = new ArrayList<>();
        JSONArray f = facts(), h = history();
        for (int i = 0; i < f.length(); i++) items.add(new String[]{"fact", f.getJSONObject(i).getString("text")});
        for (int i = 0; i < h.length(); i++) {
            JSONObject t = h.getJSONObject(i);
            items.add(new String[]{"turn", t.getString("role") + ": " + t.getString("content")});
        }
        List<String[]> out = new ArrayList<>();
        if (items.isEmpty()) return out;
        List<String> docs = new ArrayList<>();
        for (String[] it : items) docs.add(it[1]);
        for (double[] hit : new Bm25(docs).search(query, k)) out.add(items.get((int) hit[0]));
        return out;
    }

    public List<JSONObject> recent(int n) throws JSONException {
        JSONArray h = history();
        List<JSONObject> out = new ArrayList<>();
        for (int i = Math.max(0, h.length() - n); i < h.length(); i++) {
            JSONObject t = h.getJSONObject(i), m = new JSONObject();
            m.put("role", t.getString("role"));
            m.put("content", t.getString("content"));
            out.add(m);
        }
        return out;
    }

    /** Paired channel keys (made by `frozen key ...` on a PC), keyed by 4-byte id in hex. */
    public Map<String, byte[]> channelKeys() throws JSONException {
        Map<String, byte[]> out = new HashMap<>();
        JSONObject ch = data.optJSONObject("channels");
        if (ch == null) return out;
        for (java.util.Iterator<String> it = ch.keys(); it.hasNext(); ) {
            JSONObject c = ch.getJSONObject(it.next());
            out.put(c.getString("id"), Base64.getDecoder().decode(c.getString("key")));
        }
        return out;
    }
}
