package tech.finux.frozenai;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.InputStream;
import java.nio.file.Files;
import java.util.Arrays;
import java.util.List;
import org.junit.Test;

/** The phone's code must read what the PC version writes (fixtures made by
 *  the Python code in frozen_ai/) and write what the PC version reads. */
public class CrossTest {
    static byte[] res(String name) throws Exception {
        try (InputStream in = CrossTest.class.getClassLoader().getResourceAsStream(name)) {
            if (in == null) throw new IllegalStateException("missing test file " + name);
            ByteArrayOutputStream o = new ByteArrayOutputStream();
            byte[] buf = new byte[8192];
            for (int n; (n = in.read(buf)) > 0; ) o.write(buf, 0, n);
            return o.toByteArray();
        }
    }

    static final List<String> TOKS = Arrays.asList("Hello", " from", " the", " PC", " \u2744");

    @Test public void scryptMatchesRfc7914() throws Exception {
        byte[] k = Scrypt.derive("password".getBytes(), "NaCl".getBytes(), 1024, 8, 16, 64);
        StringBuilder sb = new StringBuilder();
        for (byte b : k) sb.append(String.format("%02x", b));
        assertEquals("fdbabe1c9d3472007856e7190d01e9fe7c6ad7cbc8237830e77376634b3731622eaf30d92e22a3886ff109279d9830dac727afb94a83ee6d8360cbdfa2cc0640", sb.toString());
    }

    @Test public void opensPcVault() throws Exception {
        File home = Files.createTempDirectory("fz").toFile();
        File p = Vault.pathFor(home, "jacob");
        assertEquals("c35d6aaf3b3885df.vault", p.getName());
        p.getParentFile().mkdirs();
        Files.write(p.toPath(), res("vault_jacob.json"));
        try { Vault.open(home, "jacob", "wrong horse"); fail(); } catch (Vault.WrongPassphrase expected) { }
        Vault v = Vault.open(home, "jacob", "correct horse");
        assertEquals(2, v.facts().length());
        assertEquals("I like pancakes", v.recall("what food do I like? pancakes", 1).get(0)[1]);
        v.teach("I live in Monroeville", "user");
        assertEquals(1, v.forget("igloo"));
        Vault again = Vault.open(home, "jacob", "correct horse");
        assertEquals(2, again.facts().length());
        assertEquals("hello there", again.recent(1).get(0).getString("content"));
    }

    @Test public void readsPcTones() throws Exception {
        int[] rate = new int[1];
        float[] pcm = Wave.readWav(res("tones_plain.wav"), rate);
        assertEquals(TOKS, Wave.decodeTokens(pcm, Wave.DEFAULT.withRate(rate[0])));
        byte[] blob = Wave.decodeBytes(Wave.readWav(res("tones_locked.wav"), rate), Wave.DEFAULT);
        assertTrue(Seal.isSealed(blob));
        assertEquals(TOKS, Seal.open(blob, "tone pass 123", null));
        try { Seal.open(blob, "wrong pass 9", null); fail(); } catch (IllegalArgumentException expected) { }
    }

    @Test public void ownTonesRoundTrip() throws Exception {
        byte[] wav = Wave.wavBytes(Wave.encodeTokens(TOKS, Wave.DEFAULT), Wave.RATE);
        int[] rate = new int[1];
        assertEquals(TOKS, Wave.decodeTokens(Wave.readWav(wav, rate), Wave.DEFAULT));
        byte[] locked = Wave.wavBytes(Wave.encodeBytes(Seal.sealWithPassphrase(TOKS, "tone pass 123"), Wave.DEFAULT), Wave.RATE);
        assertEquals(TOKS, Seal.open(Wave.decodeBytes(Wave.readWav(locked, rate), Wave.DEFAULT), "tone pass 123", null));
        assertTrue(Wave.musicTokens(TOKS).length > 0);
    }

    @Test public void routerSendsHardQuestionsToPc() {
        assertTrue(Engine.isHard("Write a script that renames my photos"));
        assertTrue(!Engine.isHard("hi there"));
        assertEquals("I like pancakes", Engine.remembered("remember: I like pancakes."));
        assertEquals("pancakes", Engine.forgotten("Please forget that pancakes"));
    }
}
