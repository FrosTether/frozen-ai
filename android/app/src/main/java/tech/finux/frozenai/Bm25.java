package tech.finux.frozenai;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/** Same tiny BM25 search as frozen_ai/recall.py: no embedding model needed. */
public final class Bm25 {
    private static final Pattern WORD = Pattern.compile("[\\w']+", Pattern.UNICODE_CHARACTER_CLASS);
    private static final Set<String> STOP = new HashSet<>(Arrays.asList((
            "a an the and or but if of to in on at for with is are was were be been am i you he she it we they me my "
          + "your our this that what who how do does did can will would should").split(" ")));

    public static List<String> tokenize(String text) {
        List<String> out = new ArrayList<>();
        Matcher m = WORD.matcher(text);
        while (m.find()) {
            String w = m.group().toLowerCase(Locale.ROOT);
            if (!STOP.contains(w)) out.add(w);
        }
        return out;
    }

    private final List<Map<String, Integer>> tf = new ArrayList<>();
    private final List<Integer> len = new ArrayList<>();
    private final Map<String, Double> idf = new HashMap<>();
    private final double avgdl, k1 = 1.5, b = 0.75;

    public Bm25(List<String> docs) {
        Map<String, Integer> df = new HashMap<>();
        long total = 0;
        for (String d : docs) {
            List<String> toks = tokenize(d);
            Map<String, Integer> c = new HashMap<>();
            for (String t : toks) c.merge(t, 1, Integer::sum);
            for (String t : c.keySet()) df.merge(t, 1, Integer::sum);
            tf.add(c);
            len.add(toks.size());
            total += toks.size();
        }
        int n = docs.size();
        avgdl = n > 0 ? (double) total / n : 0.0;
        for (Map.Entry<String, Integer> e : df.entrySet())
            idf.put(e.getKey(), Math.log(1 + (n - e.getValue() + 0.5) / (e.getValue() + 0.5)));
    }

    /** Returns {docIndex, score} pairs, best first. */
    public List<double[]> search(String query, int k) {
        List<String> q = tokenize(query);
        List<double[]> scores = new ArrayList<>();
        for (int i = 0; i < tf.size(); i++) {
            int dl = Math.max(1, len.get(i));
            double s = 0;
            for (String w : q) {
                Integer f = tf.get(i).get(w);
                if (f != null) s += idf.get(w) * f * (k1 + 1) / (f + k1 * (1 - b + b * dl / (avgdl == 0 ? 1 : avgdl)));
            }
            if (s > 0) scores.add(new double[]{i, s});
        }
        scores.sort((x, y) -> Double.compare(y[1], x[1]));
        return scores.subList(0, Math.min(k, scores.size()));
    }
}
