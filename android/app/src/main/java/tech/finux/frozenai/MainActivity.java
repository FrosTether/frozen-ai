package tech.finux.frozenai;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

/** One screen: the same bright page as the PC app, answered by Bridge. */
public class MainActivity extends Activity {
    private static final int PICK_FILE = 7;
    private WebView web;
    private Models models;
    private Bridge bridge;
    private ValueCallback<Uri[]> pending;

    @SuppressLint({"SetJavaScriptEnabled", "AddJavascriptInterface"})
    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        web = new WebView(this);
        setContentView(web);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setAllowFileAccess(false);      // the page is an app asset; it can't read other files
        s.setAllowContentAccess(false);
        s.setMediaPlaybackRequiresUserGesture(false);
        s.setTextZoom(100);
        models = new Models(this);
        bridge = new Bridge(this, web, models);
        web.addJavascriptInterface(bridge, "FrozenAndroid");
        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
                return true;   // never leave the app's own page
            }
        });
        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onShowFileChooser(WebView v, ValueCallback<Uri[]> cb, FileChooserParams p) {
                if (pending != null) pending.onReceiveValue(null);
                pending = cb;
                Intent i = new Intent(Intent.ACTION_GET_CONTENT).addCategory(Intent.CATEGORY_OPENABLE).setType("audio/*");
                startActivityForResult(Intent.createChooser(i, "Pick a tone file"), PICK_FILE);
                return true;
            }
        });
        if (models.prefs.getString("tier", null) != null) models.start();
        web.loadUrl("file:///android_asset/index.html");
    }

    @Override
    protected void onActivityResult(int req, int res, Intent data) {
        super.onActivityResult(req, res, data);
        if (req == PICK_FILE && pending != null) {
            pending.onReceiveValue(res == RESULT_OK && data != null && data.getData() != null ? new Uri[]{data.getData()} : null);
            pending = null;
        }
    }

    @Override
    public void onBackPressed() {
        moveTaskToBack(true);   // keep the brain loaded instead of closing
    }

    @Override
    protected void onDestroy() {
        bridge.shutdown();
        if (isFinishing()) models.stop();
        web.destroy();
        super.onDestroy();
    }
}
