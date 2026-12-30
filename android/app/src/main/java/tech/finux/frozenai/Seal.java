package tech.finux.frozenai;

import java.io.ByteArrayOutputStream;
import java.nio.charset.StandardCharsets;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import javax.crypto.AEADBadTagException;
import javax.crypto.Cipher;
import javax.crypto.spec.GCMParameterSpec;
import javax.crypto.spec.SecretKeySpec;

/** Locked tones, the same format as frozen_ai/seal.py: the answer is encrypted
 *  (AES-256-GCM) first, so the sound only carries locked bytes. */
public final class Seal {
    static final byte[] MAGIC = {'F', 'Z', '1'};
    static final int MODE_PASS = 1, MODE_CHANNEL = 2;
    private static final SecureRandom RNG = new SecureRandom();

    public static byte[] packTokens(List<String> tokens) {
        ByteArrayOutputStream o = new ByteArrayOutputStream();
        for (String t : tokens) {
            byte[] b = t.getBytes(StandardCharsets.UTF_8);
            int n = b.length;
            do { int x = n & 0x7f; n >>>= 7; o.write(x | (n != 0 ? 0x80 : 0)); } while (n != 0);
            o.write(b, 0, b.length);
        }
        return o.toByteArray();
    }

    public static List<String> unpackTokens(byte[] d) {
        List<String> out = new ArrayList<>();
        int i = 0;
        while (i < d.length) {
            int n = 0, shift = 0, x;
            do { x = d[i++] & 0xff; n |= (x & 0x7f) << shift; shift += 7; } while ((x & 0x80) != 0);
            out.add(new String(d, i, n, StandardCharsets.UTF_8));
            i += n;
        }
        return out;
    }

    public static boolean isSealed(byte[] b) {
        return b.length > 4 && b[0] == 'F' && b[1] == 'Z' && b[2] == '1' && (b[3] == MODE_PASS || b[3] == MODE_CHANNEL);
    }

    private static byte[] gcm(int mode, byte[] key, byte[] nonce, byte[] aad, byte[] in) throws Exception {
        Cipher c = Cipher.getInstance("AES/GCM/NoPadding");
        c.init(mode, new SecretKeySpec(key, "AES"), new GCMParameterSpec(128, nonce));
        c.updateAAD(aad);
        return c.doFinal(in);
    }

    public static byte[] sealWithPassphrase(List<String> tokens, String pass) throws Exception {
        int nLog2 = 14;
        byte[] salt = new byte[16], nonce = new byte[12];
        RNG.nextBytes(salt); RNG.nextBytes(nonce);
        byte[] key = Scrypt.derive(pass.getBytes(StandardCharsets.UTF_8), salt, 1 << nLog2, 8, 1, 32);
        byte[] header = new byte[33];
        System.arraycopy(MAGIC, 0, header, 0, 3);
        header[3] = MODE_PASS; header[4] = (byte) nLog2;
        System.arraycopy(salt, 0, header, 5, 16);
        System.arraycopy(nonce, 0, header, 21, 12);
        byte[] ct = gcm(Cipher.ENCRYPT_MODE, key, nonce, header, packTokens(tokens));
        byte[] out = Arrays.copyOf(header, 33 + ct.length);
        System.arraycopy(ct, 0, out, 33, ct.length);
        return out;
    }

    /** Opens a locked answer with a passphrase or with a paired channel key. */
    public static List<String> open(byte[] blob, String pass, Map<String, byte[]> channels) throws Exception {
        if (!isSealed(blob)) throw new IllegalArgumentException("Not a locked Frozen AI message.");
        try {
            if (blob[3] == MODE_PASS) {
                if (pass == null || pass.isEmpty()) throw new IllegalArgumentException("These tones are locked. Type their tone passphrase.");
                int nLog2 = blob[4];
                if (nLog2 < 10 || nLog2 > 20) throw new IllegalArgumentException("Damaged tones.");
                byte[] salt = Arrays.copyOfRange(blob, 5, 21), nonce = Arrays.copyOfRange(blob, 21, 33);
                byte[] key = Scrypt.derive(pass.getBytes(StandardCharsets.UTF_8), salt, 1 << nLog2, 8, 1, 32);
                return unpackTokens(gcm(Cipher.DECRYPT_MODE, key, nonce, Arrays.copyOf(blob, 33), Arrays.copyOfRange(blob, 33, blob.length)));
            }
            StringBuilder id = new StringBuilder();
            for (int i = 4; i < 8; i++) id.append(String.format(Locale.ROOT, "%02x", blob[i]));
            byte[] key = channels == null ? null : channels.get(id.toString());
            if (key == null) throw new IllegalArgumentException("These tones are for a paired device this vault isn't paired with.");
            return unpackTokens(gcm(Cipher.DECRYPT_MODE, key, Arrays.copyOfRange(blob, 8, 20), Arrays.copyOf(blob, 20),
                    Arrays.copyOfRange(blob, 20, blob.length)));
        } catch (AEADBadTagException e) {
            throw new IllegalArgumentException("Couldn't unlock: wrong passphrase, or the sound was changed or damaged.");
        }
    }
}
