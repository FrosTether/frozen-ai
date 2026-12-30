package tech.finux.frozenai;

import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.List;
import org.json.JSONArray;
import org.json.JSONObject;

/** Client for an OpenAI-compatible model server: llama-server on this phone,
 *  or the PC's Frozen AI app ("Let my phone use this PC"). */
public final class Llm {
    public interface Sink { void token(String t); }

    final String base, apiKey;
    final int connectMs;

    public Llm(String base, String apiKey, int connectMs) {
        this.base = base.replaceAll("/+$", "");
        this.apiKey = apiKey == null || apiKey.isEmpty() ? null : apiKey;
        this.connectMs = connectMs;
    }

    public boolean alive() {
        try {
            HttpURLConnection c = (HttpURLConnection) new URL(base + "/models").openConnection();
            c.setConnectTimeout(1500); c.setReadTimeout(2000);
            if (apiKey != null) c.setRequestProperty("Authorization", "Bearer " + apiKey);
            int code = c.getResponseCode();
            c.disconnect();
            return code == 200;
        } catch (IOException e) {
            return false;
        }
    }

    /** Streams the reply; returns how many pieces arrived. */
    public int stream(List<JSONObject> messages, int maxTokens, Sink sink) throws Exception {
        JSONObject body = new JSONObject();
        body.put("model", "local");
        body.put("messages", new JSONArray(messages));
        body.put("stream", true);
        body.put("max_tokens", maxTokens);
        body.put("temperature", 0.7);
        HttpURLConnection c = (HttpURLConnection) new URL(base + "/chat/completions").openConnection();
        c.setConnectTimeout(connectMs);
        c.setReadTimeout(300_000);
        c.setRequestMethod("POST");
        c.setDoOutput(true);
        c.setRequestProperty("Content-Type", "application/json");
        if (apiKey != null) c.setRequestProperty("Authorization", "Bearer " + apiKey);
        try (OutputStream o = c.getOutputStream()) { o.write(body.toString().getBytes(StandardCharsets.UTF_8)); }
        int code = c.getResponseCode();
        if (code == 401) throw new IOException("Your PC refused the code. Check the code in Settings.");
        if (code != 200) throw new IOException("The model answered with error " + code + ".");
        int n = 0;
        try (BufferedReader r = new BufferedReader(new InputStreamReader(c.getInputStream(), StandardCharsets.UTF_8))) {
            for (String line; (line = r.readLine()) != null; ) {
                line = line.trim();
                if (!line.startsWith("data:")) continue;
                String data = line.substring(5).trim();
                if (data.equals("[DONE]")) break;
                try {
                    JSONObject delta = new JSONObject(data).getJSONArray("choices").getJSONObject(0).optJSONObject("delta");
                    String piece = (delta == null || delta.isNull("content")) ? null : delta.optString("content");
                    if (piece != null && !piece.isEmpty()) { sink.token(piece); n++; }
                } catch (org.json.JSONException ignored) { }
            }
        } finally {
            c.disconnect();
        }
        return n;
    }
}
