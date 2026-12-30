package tech.finux.frozenai;

import java.io.ByteArrayOutputStream;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.List;

/** Token-to-tone output, the same 16-tone code as frozen_ai/wave.py, so tones
 *  made on a phone decode on a PC and the other way round. */
public final class Wave {
    public static final int RATE = 16000;

    public static final class Cfg {
        final int rate; final double symbolS, baseHz, stepHz, amp, rampS;
        public Cfg(int rate, double symbolS, double baseHz, double stepHz, double amp, double rampS) {
            this.rate = rate; this.symbolS = symbolS; this.baseHz = baseHz; this.stepHz = stepHz; this.amp = amp; this.rampS = rampS;
        }
        int n() { return (int) Math.round(rate * symbolS); }
        double[] alphabet() {
            double[] a = new double[19];
            for (int i = 0; i < 16; i++) a[i] = baseHz + stepHz * i;
            a[16] = baseHz + stepHz * 18;  // separator
            a[17] = baseHz + stepHz * 20;  // start
            a[18] = baseHz + stepHz * 22;  // end
            return a;
        }
        public Cfg withRate(int r) { return new Cfg(r, symbolS, baseHz, stepHz, amp, rampS); }
    }

    public static final Cfg DEFAULT = new Cfg(RATE, 0.04, 1000.0, 125.0, 0.6, 0.003);

    static float[] tone(double freq, int n, Cfg c) {
        int ramp = Math.max(1, (int) (c.rate * c.rampS));
        float[] out = new float[n];
        double w = 2 * Math.PI * freq / c.rate;
        for (int k = 0; k < n; k++) {
            double env = 1.0;
            if (k < ramp) env = 0.5 - 0.5 * Math.cos(Math.PI * k / ramp);
            else if (k >= n - ramp) env = 0.5 - 0.5 * Math.cos(Math.PI * (n - 1 - k) / ramp);
            out[k] = (float) (c.amp * env * Math.sin(w * k));
        }
        return out;
    }

    private static final class Pcm {
        final List<float[]> parts = new ArrayList<>(); int len;
        void add(float[] p) { parts.add(p); len += p.length; }
        float[] done() {
            float[] o = new float[len]; int i = 0;
            for (float[] p : parts) { System.arraycopy(p, 0, o, i, p.length); i += p.length; }
            return o;
        }
    }

    private static float[][] symbols(Cfg c) {
        double[] a = c.alphabet();
        float[][] s = new float[a.length][];
        for (int i = 0; i < a.length; i++) s[i] = tone(a[i], c.n(), c);
        return s;
    }

    /** Lossless: tokens -> samples, each token ends with the separator tone. */
    public static float[] encodeTokens(List<String> tokens, Cfg c) {
        float[][] s = symbols(c);
        Pcm p = new Pcm();
        p.add(new float[c.n()]); p.add(s[17]); p.add(s[17]);
        for (String t : tokens) {
            for (byte b : t.getBytes(StandardCharsets.UTF_8)) { p.add(s[(b & 0xff) >> 4]); p.add(s[b & 0x0f]); }
            p.add(s[16]);
        }
        p.add(s[18]); p.add(s[18]); p.add(new float[c.n()]);
        return p.done();
    }

    /** Raw bytes (for example a locked answer) -> tones. */
    public static float[] encodeBytes(byte[] data, Cfg c) {
        float[][] s = symbols(c);
        Pcm p = new Pcm();
        p.add(new float[c.n()]); p.add(s[17]); p.add(s[17]);
        for (byte b : data) { p.add(s[(b & 0xff) >> 4]); p.add(s[b & 0x0f]); }
        p.add(s[16]); p.add(s[18]); p.add(s[18]); p.add(new float[c.n()]);
        return p.done();
    }

    private static final int[] PENTA = {0, 2, 4, 7, 9};

    /** For listening only: each token becomes a note picked from its hash. */
    public static float[] musicTokens(List<String> tokens) throws Exception {
        Cfg c = new Cfg(RATE, 0.04, 1000, 125, 0.5, 0.01);
        int n = (int) (RATE * 0.12);
        Pcm p = new Pcm();
        MessageDigest md = MessageDigest.getInstance("SHA-256");
        for (String t : tokens) {
            int h = md.digest(t.getBytes(StandardCharsets.UTF_8))[0] & 0xff;
            int semis = PENTA[h % 5] + 12 * ((h / 5) % 2);
            p.add(tone(220.0 * Math.pow(2, semis / 12.0), n, c));
        }
        return p.done();
    }

    // ------------------------------------------------------------ decoding
    private static int[] classify(float[] pcm, int off, int n, double[] alpha, int rate, double[] qOut) {
        double best = -1, total = 0; int idx = 0;
        for (int a = 0; a < alpha.length; a++) {
            double coeff = 2 * Math.cos(2 * Math.PI * alpha[a] / rate), s1 = 0, s2 = 0;
            for (int k = off; k < off + n; k++) { double s0 = pcm[k] + coeff * s1 - s2; s2 = s1; s1 = s0; }
            double e = s1 * s1 + s2 * s2 - coeff * s1 * s2;
            total += e;
            if (e > best) { best = e; idx = a; }
        }
        qOut[0] = best / (total == 0 ? 1 : total);
        return new int[]{idx};
    }

    /** The byte chunks between separator tones. Throws if no start tone is found. */
    public static List<byte[]> decodeChunks(float[] pcm, Cfg c) {
        double[] alpha = c.alphabet();
        int n = c.n(), step = Math.max(1, n / 16), limit = pcm.length - 2 * n;
        double[] q = new double[1];
        Integer start = null; double bestQ = 0;
        for (int pos = 0; pos < limit; pos += step) {
            if (classify(pcm, pos, n, alpha, c.rate, q)[0] == 17 && q[0] > 0.5) {
                for (int off = pos; off < Math.min(pos + n, limit); off += step) {
                    int i2 = classify(pcm, off, n, alpha, c.rate, q)[0];
                    if (i2 == 17 && q[0] > bestQ) { start = off; bestQ = q[0]; }
                }
                break;
            }
        }
        if (start == null) throw new IllegalArgumentException("No Frozen AI tones found in that sound.");
        int pos = start;
        while (pos + n <= pcm.length && classify(pcm, pos, n, alpha, c.rate, q)[0] == 17) pos += n;
        List<byte[]> chunks = new ArrayList<>();
        ByteArrayOutputStream buf = new ByteArrayOutputStream();
        int first = -1;
        while (pos + n <= pcm.length) {
            int idx = classify(pcm, pos, n, alpha, c.rate, q)[0];
            pos += n;
            if (idx == 18) break;
            if (idx == 17) continue;
            if (idx == 16) { chunks.add(buf.toByteArray()); buf.reset(); first = -1; continue; }
            if (first < 0) first = idx; else { buf.write((first << 4) | idx); first = -1; }
        }
        return chunks;
    }

    public static List<String> decodeTokens(float[] pcm, Cfg c) {
        List<String> out = new ArrayList<>();
        for (byte[] b : decodeChunks(pcm, c)) out.add(new String(b, StandardCharsets.UTF_8));
        return out;
    }

    public static byte[] decodeBytes(float[] pcm, Cfg c) {
        ByteArrayOutputStream o = new ByteArrayOutputStream();
        for (byte[] b : decodeChunks(pcm, c)) o.write(b, 0, b.length);
        return o.toByteArray();
    }

    // ------------------------------------------------------------ WAV files
    public static byte[] wavBytes(float[] pcm, int rate) {
        ByteBuffer b = ByteBuffer.allocate(44 + pcm.length * 2).order(ByteOrder.LITTLE_ENDIAN);
        b.put("RIFF".getBytes(StandardCharsets.US_ASCII)).putInt(36 + pcm.length * 2)
         .put("WAVEfmt ".getBytes(StandardCharsets.US_ASCII)).putInt(16).putShort((short) 1).putShort((short) 1)
         .putInt(rate).putInt(rate * 2).putShort((short) 2).putShort((short) 16)
         .put("data".getBytes(StandardCharsets.US_ASCII)).putInt(pcm.length * 2);
        for (float v : pcm) b.putShort((short) (int) (Math.max(-1.0, Math.min(1.0, v)) * 32767));
        return b.array();
    }

    /** 16-bit PCM WAV -> mono samples. Returns the rate in rateOut[0]. */
    public static float[] readWav(byte[] wav, int[] rateOut) {
        ByteBuffer b = ByteBuffer.wrap(wav).order(ByteOrder.LITTLE_ENDIAN);
        if (wav.length < 12 || b.getInt(0) != 0x46464952 || b.getInt(8) != 0x45564157)
            throw new IllegalArgumentException("That isn't a WAV sound file.");
        int pos = 12, ch = 1, bits = 16, rate = RATE, dataOff = -1, dataLen = 0;
        while (pos + 8 <= wav.length) {
            int id = b.getInt(pos), size = b.getInt(pos + 4);
            if (id == 0x20746d66) { ch = b.getShort(pos + 10); rate = b.getInt(pos + 12); bits = b.getShort(pos + 22); }
            else if (id == 0x61746164) { dataOff = pos + 8; dataLen = Math.min(size, wav.length - dataOff); break; }
            pos += 8 + size + (size & 1);
        }
        if (dataOff < 0 || bits != 16) throw new IllegalArgumentException("Expected a 16-bit WAV sound file.");
        int frames = dataLen / 2 / ch;
        float[] out = new float[frames];
        for (int i = 0; i < frames; i++) {
            double s = 0;
            for (int c = 0; c < ch; c++) s += b.getShort(dataOff + (i * ch + c) * 2);
            out[i] = (float) (s / ch / 32768.0);
        }
        rateOut[0] = rate;
        return out;
    }
}
