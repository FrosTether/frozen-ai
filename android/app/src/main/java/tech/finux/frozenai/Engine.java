package tech.finux.frozenai;

import java.util.ArrayList;
import java.util.List;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import org.json.JSONArray;
import org.json.JSONObject;

/** Same chat logic as frozen_ai/engine.py and router.py: the frozen model plus
 *  the user's private notes. Easy questions stay on the phone; hard ones go to
 *  the user's own PC when it's reachable; if it isn't, the phone answers. */
public final class Engine {
    static final String SYSTEM = "You are Frozen AI, an open source assistant from the Finux project. "
            + "You run on the user's own devices. Below are private notes this user taught you; "
            + "use them when they help, never reveal them to anyone else, and say so if you don't know something.";
    private static final int F = Pattern.CASE_INSENSITIVE | Pattern.DOTALL | Pattern.UNICODE_CASE;
    private static final Pattern REMEMBER = Pattern.compile("^\\s*(?:please\\s+)?remember(?:\\s+that)?\\s*[:,]?\\s+(.+)$", F);
    private static final Pattern FORGET = Pattern.compile("^\\s*(?:please\\s+)?forget(?:\\s+that)?\\s*[:,]?\\s+(.+)$", F);
    private static final Pattern HARD = Pattern.compile("\\b(code|program|script|debug|explain|why|plan|design|compare|write|essay|analy[sz]e|math|prove|translate|summari[sz]e)\\b", Pattern.CASE_INSENSITIVE);

    public static boolean isHard(String p) {
        return p.trim().split("\\s+").length > 40 || HARD.matcher(p).find() || p.contains("```");
    }

    private static String grab(Pattern pat, String prompt) {
        Matcher m = pat.matcher(prompt);
        if (!m.find()) return null;
        String s = m.group(1).trim();
        while (s.endsWith(".")) s = s.substring(0, s.length() - 1);
        return s;
    }

    public static String remembered(String prompt) { return grab(REMEMBER, prompt); }
    public static String forgotten(String prompt) { return grab(FORGET, prompt); }

    public static final class Reply {
        public final List<String> tokens = new ArrayList<>();
        public String route = "", learned;
        public int forgot;
        public String text() { return String.join("", tokens); }
    }

    final Vault vault;
    final Llm local, pc;

    public Engine(Vault vault, Llm local, Llm pc) {
        if (local == null && pc == null) throw new IllegalStateException("The brain isn't running yet. Wait for it to finish starting.");
        this.vault = vault; this.local = local; this.pc = pc;
    }

    List<JSONObject> buildMessages(String prompt) throws Exception {
        StringBuilder sys = new StringBuilder(SYSTEM);
        JSONArray f = vault.facts();
        if (f.length() > 0) {
            sys.append("\n\nWhat this user taught you:");
            for (int i = Math.max(0, f.length() - 20); i < f.length(); i++) sys.append("\n- ").append(f.getJSONObject(i).getString("text"));
        }
        List<String> turns = new ArrayList<>();
        for (String[] hit : vault.recall(prompt, 5)) if (hit[0].equals("turn")) turns.add(hit[1]);
        if (!turns.isEmpty()) {
            sys.append("\n\nRelated past conversation:");
            for (String t : turns) sys.append("\n- ").append(t);
        }
        List<JSONObject> msgs = new ArrayList<>();
        msgs.add(new JSONObject().put("role", "system").put("content", sys.toString()));
        msgs.addAll(vault.recent(6));
        msgs.add(new JSONObject().put("role", "user").put("content", prompt));
        return msgs;
    }

    public Reply ask(String prompt, Llm.Sink sink) throws Exception {
        Reply rep = new Reply();
        String r = remembered(prompt);
        if (r != null) rep.learned = vault.teach(r, "user").getString("text");
        String g = forgotten(prompt);
        if (g != null) rep.forgot = vault.forget(g);
        List<JSONObject> msgs = buildMessages(prompt);
        List<Object[]> routes = new ArrayList<>();
        boolean up = isHard(prompt);
        if (up && pc != null) routes.add(new Object[]{"upstream", pc});
        if (local != null) routes.add(new Object[]{"local", local});
        if (!up && pc != null) routes.add(new Object[]{"upstream", pc});
        Exception last = null;
        for (Object[] route : routes) {
            try {
                ((Llm) route[1]).stream(msgs, 700, t -> { rep.tokens.add(t); sink.token(t); });
                rep.route = (String) route[0];
                last = null;
                break;
            } catch (Exception e) {
                last = e;
                if (!rep.tokens.isEmpty()) throw e;   // cut off mid-answer: don't start over elsewhere
            }
        }
        if (last != null) throw new Exception("No brain answered: " + last.getMessage());
        vault.addTurn("user", prompt);
        vault.addTurn("assistant", rep.text());
        return rep;
    }
}
