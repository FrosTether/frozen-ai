package tech.finux.frozenai;

import java.security.GeneralSecurityException;
import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;

/** scrypt (RFC 7914), the same key stretching the PC version uses, so a vault
 *  made on a PC opens on the phone and the other way round. */
public final class Scrypt {
    private Scrypt() {}

    public static byte[] derive(byte[] pass, byte[] salt, int n, int r, int p, int dkLen) throws GeneralSecurityException {
        if (n < 2 || (n & (n - 1)) != 0) throw new IllegalArgumentException("N must be a power of 2");
        byte[] b = pbkdf2(pass, salt, 1, p * 128 * r);
        int[] xy = new int[64 * r];
        int[] v = new int[32 * r * n];
        for (int i = 0; i < p; i++) smix(b, i * 128 * r, r, n, v, xy);
        return pbkdf2(pass, b, 1, dkLen);
    }

    static byte[] pbkdf2(byte[] pass, byte[] salt, int iterations, int dkLen) throws GeneralSecurityException {
        Mac mac = Mac.getInstance("HmacSHA256");
        // HMAC accepts an empty key in theory; javax doesn't, so never pass one (vaults need 8+ chars anyway).
        mac.init(new SecretKeySpec(pass.length == 0 ? new byte[1] : pass, "HmacSHA256"));
        byte[] out = new byte[dkLen];
        byte[] block = new byte[salt.length + 4];
        System.arraycopy(salt, 0, block, 0, salt.length);
        int hLen = 32;
        for (int i = 1, off = 0; off < dkLen; i++, off += hLen) {
            block[salt.length] = (byte) (i >>> 24);
            block[salt.length + 1] = (byte) (i >>> 16);
            block[salt.length + 2] = (byte) (i >>> 8);
            block[salt.length + 3] = (byte) i;
            byte[] u = mac.doFinal(block);
            byte[] t = u.clone();
            for (int c = 1; c < iterations; c++) {
                u = mac.doFinal(u);
                for (int k = 0; k < t.length; k++) t[k] ^= u[k];
            }
            System.arraycopy(t, 0, out, off, Math.min(hLen, dkLen - off));
        }
        return out;
    }

    private static void smix(byte[] b, int bi, int r, int n, int[] v, int[] xy) {
        int words = 32 * r;
        int[] x = new int[words];
        for (int k = 0; k < words; k++) {
            int j = bi + k * 4;
            x[k] = (b[j] & 0xff) | (b[j + 1] & 0xff) << 8 | (b[j + 2] & 0xff) << 16 | (b[j + 3] & 0xff) << 24;
        }
        int[] y = new int[words];
        for (int i = 0; i < n; i++) {
            System.arraycopy(x, 0, v, i * words, words);
            blockMix(x, y, r);
        }
        for (int i = 0; i < n; i++) {
            int j = x[(2 * r - 1) * 16] & (n - 1);
            for (int k = 0; k < words; k++) x[k] ^= v[j * words + k];
            blockMix(x, y, r);
        }
        for (int k = 0; k < words; k++) {
            int j = bi + k * 4, w = x[k];
            b[j] = (byte) w; b[j + 1] = (byte) (w >>> 8); b[j + 2] = (byte) (w >>> 16); b[j + 3] = (byte) (w >>> 24);
        }
    }

    /** BlockMix with Salsa20/8; result written back into b, y is scratch. */
    private static void blockMix(int[] b, int[] y, int r) {
        int[] t = new int[16];
        System.arraycopy(b, (2 * r - 1) * 16, t, 0, 16);
        for (int i = 0; i < 2 * r; i++) {
            for (int k = 0; k < 16; k++) t[k] ^= b[i * 16 + k];
            salsa8(t);
            // even blocks go first, odd blocks second
            int dst = (i % 2 == 0) ? (i / 2) * 16 : (r + i / 2) * 16;
            System.arraycopy(t, 0, y, dst, 16);
        }
        System.arraycopy(y, 0, b, 0, 32 * r);
    }

    private static int rl(int a, int b) { return (a << b) | (a >>> (32 - b)); }

    private static void salsa8(int[] b) {
        int[] x = b.clone();
        for (int i = 0; i < 8; i += 2) {
            x[4] ^= rl(x[0] + x[12], 7);  x[8] ^= rl(x[4] + x[0], 9);
            x[12] ^= rl(x[8] + x[4], 13); x[0] ^= rl(x[12] + x[8], 18);
            x[9] ^= rl(x[5] + x[1], 7);   x[13] ^= rl(x[9] + x[5], 9);
            x[1] ^= rl(x[13] + x[9], 13); x[5] ^= rl(x[1] + x[13], 18);
            x[14] ^= rl(x[10] + x[6], 7); x[2] ^= rl(x[14] + x[10], 9);
            x[6] ^= rl(x[2] + x[14], 13); x[10] ^= rl(x[6] + x[2], 18);
            x[3] ^= rl(x[15] + x[11], 7); x[7] ^= rl(x[3] + x[15], 9);
            x[11] ^= rl(x[7] + x[3], 13); x[15] ^= rl(x[11] + x[7], 18);
            x[1] ^= rl(x[0] + x[3], 7);   x[2] ^= rl(x[1] + x[0], 9);
            x[3] ^= rl(x[2] + x[1], 13);  x[0] ^= rl(x[3] + x[2], 18);
            x[6] ^= rl(x[5] + x[4], 7);   x[7] ^= rl(x[6] + x[5], 9);
            x[4] ^= rl(x[7] + x[6], 13);  x[5] ^= rl(x[4] + x[7], 18);
            x[11] ^= rl(x[10] + x[9], 7); x[8] ^= rl(x[11] + x[10], 9);
            x[9] ^= rl(x[8] + x[11], 13); x[10] ^= rl(x[9] + x[8], 18);
            x[12] ^= rl(x[15] + x[14], 7); x[13] ^= rl(x[12] + x[15], 9);
            x[14] ^= rl(x[13] + x[12], 13); x[15] ^= rl(x[14] + x[13], 18);
        }
        for (int i = 0; i < 16; i++) b[i] += x[i];
    }
}
