package com.nseorderblock.pro;
import android.app.Activity;
import android.os.Bundle;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

public class MainActivity extends Activity {
  @Override protected void onCreate(Bundle b) {
    super.onCreate(b);
    if (!Python.isStarted()) Python.start(new AndroidPlatform(this));
    int port = Python.getInstance().getModule("main").callAttr("start", getFilesDir().getAbsolutePath()).toInt();
    WebView w = new WebView(this);
    w.getSettings().setJavaScriptEnabled(true);
    w.setWebViewClient(new WebViewClient());
    w.setFitsSystemWindows(true);
    setContentView(w);
    w.loadUrl("http://127.0.0.1:" + port + "/");
  }
}
