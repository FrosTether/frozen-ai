package tech.finux.frozenai;

import android.app.ActivityManager;
import android.content.Context;
import android.content.SharedPreferences;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.security.MessageDigest;
import java.util.Locale;
import org.json.JSONArray;
import org.json.JSONObject;

/** The phone's brain: download a small Qwen model once, pin its SHA-256, and
 *  run the bundled llama.cpp server (libllama_server.so) on 127.0.0.1. */
public final class Models {
    public static final int PORT = 8725;

    static final String[][] TIERS = {
        // name, model, hf repo, file, file GB, RAM GB, good for
        {"nano", "Qwen3.5-0.8B", "unsloth/Qwen3.5-0.8B-GGUF", "Qwen3.5-0.8B-Q4_K_M.gguf", "0.53", "1.5",
            "short replies, commands, yes/no, recall of your own notes; weak at reasoning"},
        {"small", "Qwen3.5-2B", "unsloth/Qwen3.5-2B-GGUF", "Qwen3.5-2B-Q4_K_M.gguf", "1.28", "3.0",
            "everyday chat and summaries; still drops facts on long tasks"},
    };

    final Context ctx;
    final SharedPreferences prefs;
    volatile String state = "off", error = "";
    volatile boolean dlActive;
    volatile long dlDone, dlTotal;
    volatile String dlError = "";
    private Process proc;

    Models(Context ctx) {
        this.ctx = ctx;
        this.prefs = ctx.getSharedPreferences("frozen", Context.MODE_PRIVATE);
    }

    static String[] tier(String name) {
        for (String[] t : TIERS) if (t[0].equals(name)) return t;
        return null;
    }

    double ramGb() {
        ActivityManager.MemoryInfo mi = new ActivityManager.MemoryInfo();
        ((ActivityManager) ctx.getSystemService(Context.ACTIVITY_SERVICE)).getMemoryInfo(mi);
        return mi.totalMem / 1024.0 / 1024.0 / 1024.0;
    }

    String recommended() {
        double ram = ramGb();
        String best = "nano";
        for (String[] t : TIERS) if (Double.parseDouble(t[5]) <= ram) best = t[0];
        return best;
    }

    File dir() { return new File(ctx.getFilesDir(), "models"); }
    File file(String[] t) { return new File(dir(), t[3]); }

    boolean ready(String name) {
        if ("relay".equals(name)) return true;
        String[] t = tier(name);
        return t != null && file(t).exists();
    }

    JSONArray tiersJson() throws Exception {
        JSONArray a = new JSONArray();
        double ram = ramGb();
        for (String[] t : TIERS) {
            a.put(new JSONObject().put("name", t[0]).put("model", t[1]).put("file_gb", Double.parseDouble(t[4]))
                    .put("ram_gb", Double.parseDouble(t[5])).put("fits", Double.parseDouble(t[5]) <= ram)
                    .put("does", t[6]).put("ready", ready(t[0])));
        }
        return a;
    }

    // ------------------------------------------------------------ download
    synchronized void download(String name) {
        String[] t = tier(name);
        if (t == null || dlActive) return;
        dlActive = true; dlDone = 0; dlTotal = (long) (Double.parseDouble(t[4]) * 1e9); dlError = "";
        new Thread(() -> {
            try {
                dir().mkdirs();
                File dest = file(t), part = new File(dir(), t[3] + ".part");
                long have = part.exists() ? part.length() : 0;
                HttpURLConnection c = (HttpURLConnection) new URL("https://huggingface.co/" + t[2] + "/resolve/main/" + t[3]).openConnection();
                c.setRequestProperty("User-Agent", "frozen-ai-android");
                c.setConnectTimeout(30_000); c.setReadTimeout(60_000);
                if (have > 0) c.setRequestProperty("Range", "bytes=" + have + "-");   // resume a dropped download
                int code = c.getResponseCode();
                if (code != 200 && code != 206) throw new Exception("the server answered " + code);
                if (code == 200) have = 0;
                long len = c.getContentLengthLong();
                if (len > 0) dlTotal = len + have;
                try (InputStream in = c.getInputStream(); FileOutputStream out = new FileOutputStream(part, have > 0)) {
                    byte[] buf = new byte[1 << 16];
                    long got = have;
                    for (int n; (n = in.read(buf)) > 0; ) { out.write(buf, 0, n); got += n; dlDone = got; }
                }
                if (!part.renameTo(dest)) throw new Exception("couldn't save the file");
                prefs.edit().putString("pin:" + t[3], sha256(dest)).apply();   // freeze it
                dlActive = false;
                start();
            } catch (Exception e) {
                dlError = "Download stopped: " + e.getMessage() + ". Pick the brain again to carry on where it stopped.";
                dlActive = false;
            }
        }, "frozen-download").start();
    }

    static String sha256(File f) throws Exception {
        MessageDigest md = MessageDigest.getInstance("SHA-256");
        try (InputStream in = new FileInputStream(f)) {
            byte[] buf = new byte[1 << 20];
            for (int n; (n = in.read(buf)) > 0; ) md.update(buf, 0, n);
        }
        StringBuilder sb = new StringBuilder();
        for (byte b : md.digest()) sb.append(String.format(Locale.ROOT, "%02x", b));
        return sb.toString();
    }

    // ------------------------------------------------------------ run
    String url() { return "http://127.0.0.1:" + PORT + "/v1"; }

    synchronized void start() {
        String name = prefs.getString("tier", null);
        String[] t = tier(name == null ? "" : name);
        if (t == null || !file(t).exists()) return;
        if (proc != null && proc.isAlive()) return;
        if ("starting".equals(state)) return;
        state = "starting"; error = "";
        new Thread(() -> {
            try {
                if (new Llm(url(), null, 1000).alive()) { state = "ready"; return; }   // still up from before
                File model = file(t);
                String want = prefs.getString("pin:" + t[3], null);
                String got = sha256(model);
                if (want == null) prefs.edit().putString("pin:" + t[3], got).apply();
                else if (!want.equals(got)) {
                    state = "error";
                    error = "The brain file changed since it was downloaded, so Frozen AI won't run it. Pick the brain size again to get a fresh copy.";
                    model.delete();
                    return;
                }
                File exe = new File(ctx.getApplicationInfo().nativeLibraryDir, "libllama_server.so");
                if (!exe.exists()) { state = "missing"; error = "The brain program is missing from this app build."; return; }
                int threads = Math.max(1, Math.min(4, Runtime.getRuntime().availableProcessors() - 1));
                File log = new File(dir(), "server.log");
                ProcessBuilder pb = new ProcessBuilder(exe.getAbsolutePath(), "-m", model.getAbsolutePath(),
                        "--host", "127.0.0.1", "--port", String.valueOf(PORT),
                        "-c", "nano".equals(t[0]) ? "2048" : "3072", "-t", String.valueOf(threads));
                pb.redirectErrorStream(true);
                pb.redirectOutput(log);
                synchronized (this) { proc = pb.start(); }
                Llm probe = new Llm(url(), null, 1000);
                for (int i = 0; i < 600; i++) {
                    if (!proc.isAlive()) {
                        state = "error";
                        error = "The brain stopped while starting. " + tail(log);
                        return;
                    }
                    if (probe.alive()) { state = "ready"; return; }
                    Thread.sleep(500);
                }
                state = "error"; error = "The brain took too long to start.";
            } catch (Exception e) {
                state = "error"; error = "The brain couldn't start: " + e.getMessage();
            }
        }, "frozen-model").start();
    }

    static String tail(File f) {
        try {
            byte[] b = java.nio.file.Files.readAllBytes(f.toPath());
            int from = Math.max(0, b.length - 400);
            return new String(b, from, b.length - from, "UTF-8");
        } catch (Exception e) { return ""; }
    }

    synchronized void stop() {
        if (proc != null) { proc.destroy(); proc = null; }
        state = "off";
    }
}
