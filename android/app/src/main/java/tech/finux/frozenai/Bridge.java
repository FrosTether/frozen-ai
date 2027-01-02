package tech.finux.frozenai;

import android.app.Activity;
import android.content.Intent;
import android.content.SharedPreferences;
import android.net.Uri;
import android.webkit.JavascriptInterface;
import android.webkit.WebView;
import androidx.core.content.FileProvider;
import java.io.File;
import java.io.FileOutputStream;
import java.util.ArrayList;
import java.util.Base64;
import java.util.List;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import org.json.JSONArray;
import org.json.JSONObject;

/** Answers the page's calls (the same calls frozen_ai/app.py answers on a PC). */
public final class Bridge {
    private final Activity act;
    private final WebView web;
    private final Models models;
    private final SharedPreferences prefs;
    private final ExecutorService pool = Executors.newFixedThreadPool(3);
    private volatile Vault vault;
    private volatile List<String> lastTokens = new ArrayList<>();

    Bridge(Activity act, WebView web, Models models) {
        this.act = act; this.web = web; this.models = models;
        this.prefs = models.prefs;
    }

    File home() { return act.getFilesDir(); }

    private void js(String script) { act.runOnUiThread(() -> web.evaluateJavascript(script, null)); }

    @JavascriptInterface
    public void call(final int id, final String method, final String argsJson) {
        pool.submit(() -> {
            try {
                JSONObject a = new JSONObject(argsJson == null || argsJson.isEmpty() ? "{}" : argsJson);
                JSONObject out = dispatch(id, method, a);
                js("__fa(" + id + ",'done'," + JSONObject.quote(out.toString()) + ")");
            } catch (Throwable e) {
                String m = e.getMessage() == null ? e.getClass().getSimpleName() : e.getMessage();
                js("__fa(" + id + ",'err'," + JSONObject.quote(m) + ")");
            }
        });
    }

    private JSONObject dispatch(int id, String m, JSONObject a) throws Exception {
        switch (m) {
            case "status": return status();
            case "setup": {
                String t = a.optString("tier");
                if (!"relay".equals(t) && Models.tier(t) == null) throw new Exception("Unknown brain size.");
                prefs.edit().putString("tier", t).apply();
                if ("relay".equals(t)) models.stop();
                else if (models.ready(t)) { models.stop(); models.start(); }
                else models.download(t);
                return status();
            }
            case "unlock": {
                String user = a.optString("user").trim().replaceAll("\\s+", " ");
                String pass = a.optString("pass");
                if (user.isEmpty()) throw new Exception("Type your name first.");
                vault = Vault.exists(home(), user) ? Vault.open(home(), user, pass) : Vault.create(home(), user, pass, true);
                lastTokens = new ArrayList<>();
                prefs.edit().putString("user", user).apply();
                return status();
            }
            case "lock": vault = null; lastTokens = new ArrayList<>(); return status();
            case "chat": return chat(id, a.optString("prompt"));
            case "facts": return facts();
            case "teach": need().teach(a.optString("text"), "user"); return facts();
            case "forget": { int n = need().forget(a.optString("text")); return facts().put("removed", n); }
            case "wave": return wave(a.optString("mode", "data"), a.optString("pass"));
            case "decode": return decode(a.optString("wav_b64"), a.optString("pass"));
            case "set_pc": {
                String url = a.optString("url").trim().replaceAll("/+$", "");
                if (!url.isEmpty() && !url.startsWith("http://") && !url.startsWith("https://")) url = "http://" + url;
                if (url.endsWith("/v1")) url = url.substring(0, url.length() - 3);
                prefs.edit().putString("pc_url", url)
                        .putString("pc_code", a.optString("code").trim().toLowerCase().replaceAll("\\s+", " ")).apply();
                return status();
            }
            case "share_wave": return share(a.optString("wav_b64"));
            default: throw new Exception("This phone app can't do " + m + ".");
        }
    }

    private Vault need() throws Exception {
        if (vault == null) throw new Exception("Unlock your vault first.");
        return vault;
    }

    JSONObject status() throws Exception {
        String tier = prefs.getString("tier", null), user = prefs.getString("user", "");
        String pc = prefs.getString("pc_url", "");
        return new JSONObject()
                .put("platform", "android")
                .put("ram_gb", Math.round(models.ramGb() * 10) / 10.0)
                .put("recommended", models.recommended())
                .put("tiers", models.tiersJson())
                .put("tier", tier == null ? JSONObject.NULL : tier)
                .put("model_ready", tier != null && models.ready(tier))
                .put("download", new JSONObject().put("active", models.dlActive).put("done", models.dlDone)
                        .put("total", models.dlTotal).put("error", models.dlError))
                .put("server", models.state)
                .put("server_error", models.error)
                .put("unlocked", vault == null ? JSONObject.NULL : vault.user)
                .put("user", user)
                .put("vault_exists", !user.isEmpty() && Vault.exists(home(), user))
                .put("pc_url", pc)
                .put("pc_set", !pc.isEmpty())
                .put("lan", new JSONObject().put("on", false).put("address", "").put("code", ""));
    }

    private JSONObject chat(final int id, String prompt) throws Exception {
        Vault v = need();
        String tier = prefs.getString("tier", "");
        Llm local = (!"relay".equals(tier) && "ready".equals(models.state)) ? new Llm(models.url(), null, 2000) : null;
        String pc = prefs.getString("pc_url", "");
        Llm up = pc.isEmpty() ? null : new Llm(pc + "/v1", prefs.getString("pc_code", ""), 3000);
        Engine.Reply rep = new Engine(v, local, up).ask(prompt,
                t -> js("__fa(" + id + ",'tok'," + JSONObject.quote(t) + ")"));
        lastTokens = rep.tokens;
        return new JSONObject().put("route", rep.route)
                .put("learned", rep.learned == null ? JSONObject.NULL : rep.learned).put("forgot", rep.forgot);
    }

    private JSONObject facts() throws Exception {
        JSONArray out = new JSONArray(), f = need().facts();
        for (int i = 0; i < f.length(); i++) {
            JSONObject o = f.getJSONObject(i);
            out.put(new JSONObject().put("id", o.getString("id")).put("text", o.getString("text")));
        }
        return new JSONObject().put("facts", out);
    }

    private JSONObject wave(String mode, String pass) throws Exception {
        if (lastTokens.isEmpty()) throw new Exception("Ask something first, then turn the answer into tones.");
        float[] pcm;
        if ("music".equals(mode)) pcm = Wave.musicTokens(lastTokens);
        else if ("locked".equals(mode)) {
            if (pass.length() < 16 || pass.chars().distinct().count() < 8)
                throw new Exception("Use a tone passphrase of at least 16 characters, with at least 8 different ones.");
            pcm = Wave.encodeBytes(Seal.sealWithPassphrase(lastTokens, pass), Wave.DEFAULT);
        } else pcm = Wave.encodeTokens(lastTokens, Wave.DEFAULT);
        return new JSONObject().put("wav_b64", Base64.getEncoder().encodeToString(Wave.wavBytes(pcm, Wave.RATE)))
                .put("seconds", Math.round(pcm.length / 1600.0) / 10.0);
    }

    private JSONObject decode(String b64, String pass) throws Exception {
        int[] rate = new int[1];
        float[] pcm = Wave.readWav(Base64.getDecoder().decode(b64), rate);
        Wave.Cfg c = Wave.DEFAULT.withRate(rate[0]);
        byte[] blob = Wave.decodeBytes(pcm, c);
        if (Seal.isSealed(blob)) {
            List<String> t = Seal.open(blob, pass, vault == null ? null : vault.channelKeys());
            return new JSONObject().put("text", String.join("", t)).put("locked", true);
        }
        return new JSONObject().put("text", String.join("", Wave.decodeTokens(pcm, c))).put("locked", false);
    }

    private JSONObject share(String b64) throws Exception {
        File dir = new File(act.getCacheDir(), "shared");
        dir.mkdirs();
        File f = new File(dir, "frozen-ai-tones.wav");
        try (FileOutputStream o = new FileOutputStream(f)) { o.write(Base64.getDecoder().decode(b64)); }
        Uri uri = FileProvider.getUriForFile(act, act.getPackageName() + ".files", f);
        Intent send = new Intent(Intent.ACTION_SEND).setType("audio/wav").putExtra(Intent.EXTRA_STREAM, uri)
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
        act.runOnUiThread(() -> act.startActivity(Intent.createChooser(send, "Share the tones")));
        return new JSONObject().put("ok", true);
    }

    void shutdown() { pool.shutdownNow(); }
}
