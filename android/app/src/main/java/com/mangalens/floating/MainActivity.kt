package com.mangalens.floating

import android.Manifest
import android.app.Activity
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.drawable.GradientDrawable
import android.media.projection.MediaProjectionManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.text.InputType
import android.util.TypedValue
import android.view.Gravity
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat

class MainActivity : AppCompatActivity() {

    private lateinit var urlInput: EditText
    private lateinit var tokenInput: EditText
    private lateinit var startBtn: Button
    private lateinit var permStatusTv: TextView
    private var selectedLang: String = "ja"
    private val langButtons = mutableMapOf<String, TextView>()

    private val screenCaptureLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) { result ->
        if (result.resultCode == Activity.RESULT_OK && result.data != null) {
            val svcIntent = Intent(this, OverlayService::class.java).apply {
                action = OverlayService.ACTION_START
                putExtra(OverlayService.EXTRA_RESULT_CODE, result.resultCode)
                putExtra(OverlayService.EXTRA_RESULT_DATA, result.data)
            }
            ContextCompat.startForegroundService(this, svcIntent)
            Toast.makeText(this, "悬浮球已开启！去 X 点一下就能翻译", Toast.LENGTH_SHORT).show()
            moveTaskToBack(true)
        } else {
            Toast.makeText(this, "需要允许录屏/截屏权限才能自动截漫画哦", Toast.LENGTH_SHORT).show()
        }
    }

    private val notifPermLauncher = registerForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) {
        // Proceed regardless; notification is helpful but not blocking
        requestScreenCapture()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        selectedLang = Prefs.getLang(this)
        setContentView(buildUi())
    }

    override fun onResume() {
        super.onResume()
        refreshStatus()
    }

    private fun dp(v: Int): Int =
        TypedValue.applyDimension(
            TypedValue.COMPLEX_UNIT_DIP,
            v.toFloat(),
            resources.displayMetrics
        ).toInt()

    private fun pillBg(fillHex: String, strokeHex: String? = null, radiusDp: Int = 12): GradientDrawable =
        GradientDrawable().apply {
            shape = GradientDrawable.RECTANGLE
            cornerRadius = dp(radiusDp).toFloat()
            setColor(Color.parseColor(fillHex))
            if (strokeHex != null) {
                setStroke(dp(1), Color.parseColor(strokeHex))
            }
        }

    private fun buildUi(): ScrollView {
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(48), dp(20), dp(32))
            setBackgroundColor(Color.parseColor("#0F1117"))
        }

        val title = TextView(this).apply {
            text = "MangaLens"
            setTextColor(Color.WHITE)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 26f)
        }
        val subtitle = TextView(this).apply {
            text = "悬浮球一键看漫画 · 上半屏半透明浮窗 · 点外面自动收起"
            setTextColor(Color.parseColor("#9BA3B4"))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 13f)
            setPadding(0, dp(4), 0, dp(20))
        }

        // Settings Card
        val card = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundResource(R.drawable.bg_card)
            setPadding(dp(16), dp(16), dp(16), dp(16))
        }

        val urlLabel = TextView(this).apply {
            text = "云端服务地址（Cloud Run URL）"
            setTextColor(Color.parseColor("#D5DCEB"))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 13f)
        }
        urlInput = EditText(this).apply {
            hint = "https://xxxx.run.app"
            setHintTextColor(Color.parseColor("#5F6778"))
            setTextColor(Color.WHITE)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 14f)
            setBackgroundResource(R.drawable.bg_input)
            setPadding(dp(12), dp(10), dp(12), dp(10))
            isSingleLine = true
            inputType = InputType.TYPE_TEXT_VARIATION_URI
            setText(Prefs.getServerUrl(this@MainActivity))
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply { topMargin = dp(6); bottomMargin = dp(14) }
        }

        val tokenLabel = TextView(this).apply {
            text = "访问密码（X-Access-Token，可留空）"
            setTextColor(Color.parseColor("#D5DCEB"))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 13f)
        }
        tokenInput = EditText(this).apply {
            hint = "你部署时设置的密码"
            setHintTextColor(Color.parseColor("#5F6778"))
            setTextColor(Color.WHITE)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 14f)
            setBackgroundResource(R.drawable.bg_input)
            setPadding(dp(12), dp(10), dp(12), dp(10))
            isSingleLine = true
            setText(Prefs.getAccessToken(this@MainActivity))
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply { topMargin = dp(6); bottomMargin = dp(14) }
        }

        val langLabel = TextView(this).apply {
            text = "漫画语言"
            setTextColor(Color.parseColor("#D5DCEB"))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 13f)
        }
        val langRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply { topMargin = dp(8) }
        }

        listOf("ja" to "日语", "ko" to "韩语", "en" to "英语").forEach { (code, label) ->
            val chip = TextView(this).apply {
                text = label
                gravity = Gravity.CENTER
                setTextSize(TypedValue.COMPLEX_UNIT_SP, 14f)
                setPadding(0, dp(9), 0, dp(9))
                layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f).apply {
                    marginEnd = dp(8)
                }
                setOnClickListener {
                    selectedLang = code
                    updateLangChips()
                    savePrefs()
                }
            }
            langButtons[code] = chip
            langRow.addView(chip)
        }
        updateLangChips()

        card.addView(urlLabel)
        card.addView(urlInput)
        card.addView(tokenLabel)
        card.addView(tokenInput)
        card.addView(langLabel)
        card.addView(langRow)

        // Overlay permission row
        permStatusTv = TextView(this).apply {
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 13f)
            setPadding(dp(14), dp(12), dp(14), dp(12))
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply { topMargin = dp(14) }
            setOnClickListener { openOverlayPermissionSettings() }
        }

        // Start / Stop button
        startBtn = Button(this).apply {
            setTextColor(Color.parseColor("#11131A"))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 16f)
            isAllCaps = false
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                dp(50)
            ).apply { topMargin = dp(16) }
            setOnClickListener { onToggleFloatingBall() }
        }

        // Usage tips
        val tips = TextView(this).apply {
            text = "使用小贴士：\n" +
                "1. 开启悬浮球后切到 X（推特）看漫画，点屏幕边上的「译」字小球即可自动截屏翻译。\n" +
                "2. 翻译条默认浮在屏幕上半部分，按住顶部栏可任意拖动，点浮窗外面立刻收起。\n" +
                "3. 仅发送 OCR 提取后的纯文字给 AI，不会把漫画原图喂给 AI。"
            setTextColor(Color.parseColor("#8A93A5"))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 12.5f)
            setLineSpacing(dp(4).toFloat(), 1.0f)
            setPadding(dp(4), dp(20), dp(4), 0)
        }

        root.addView(title)
        root.addView(subtitle)
        root.addView(card)
        root.addView(permStatusTv)
        root.addView(startBtn)
        root.addView(tips)

        return ScrollView(this).apply {
            isFillViewport = true
            addView(root)
        }
    }

    private fun updateLangChips() {
        langButtons.forEach { (code, tv) ->
            if (code == selectedLang) {
                tv.background = pillBg("#FF9E44", null, 10)
                tv.setTextColor(Color.parseColor("#11131A"))
            } else {
                tv.background = pillBg("#0F1117", "#33FFFFFF", 10)
                tv.setTextColor(Color.parseColor("#C7D0E0"))
            }
        }
    }

    private fun savePrefs() {
        Prefs.save(this, urlInput.text.toString(), tokenInput.text.toString(), selectedLang)
    }

    private fun refreshStatus() {
        val hasOverlay = Settings.canDrawOverlays(this)
        if (hasOverlay) {
            permStatusTv.text = "✅ 悬浮窗权限已开启"
            permStatusTv.setTextColor(Color.parseColor("#7CE39A"))
            permStatusTv.background = pillBg("#15241B", "#337CE39A", 12)
        } else {
            permStatusTv.text = "⚠️ 点这里先开启「悬浮窗权限」（显示在其他应用上层）"
            permStatusTv.setTextColor(Color.parseColor("#FFB35C"))
            permStatusTv.background = pillBg("#261E14", "#44FFB35C", 12)
        }

        if (OverlayService.isRunning) {
            startBtn.text = "停止悬浮球"
            startBtn.background = pillBg("#FF6B6B", null, 14)
            startBtn.setTextColor(Color.WHITE)
        } else {
            startBtn.text = "开启悬浮球"
            startBtn.background = pillBg("#FF9E44", null, 14)
            startBtn.setTextColor(Color.parseColor("#11131A"))
        }
    }

    private fun openOverlayPermissionSettings() {
        val intent = Intent(
            Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
            Uri.parse("package:$packageName")
        )
        startActivity(intent)
    }

    private fun onToggleFloatingBall() {
        savePrefs()
        if (OverlayService.isRunning) {
            val stopIntent = Intent(this, OverlayService::class.java).apply {
                action = OverlayService.ACTION_STOP
            }
            startService(stopIntent)
            startBtn.postDelayed({ refreshStatus() }, 250)
            return
        }

        val url = urlInput.text.toString().trim()
        if (url.isEmpty() || !url.startsWith("http")) {
            Toast.makeText(this, "请先填写以 https:// 开头的云端地址", Toast.LENGTH_SHORT).show()
            return
        }

        if (!Settings.canDrawOverlays(this)) {
            Toast.makeText(this, "请先允许「显示在其他应用上层」权限", Toast.LENGTH_SHORT).show()
            openOverlayPermissionSettings()
            return
        }

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS)
            != PackageManager.PERMISSION_GRANTED
        ) {
            notifPermLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
        } else {
            requestScreenCapture()
        }
    }

    private fun requestScreenCapture() {
        val mgr = getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
        screenCaptureLauncher.launch(mgr.createScreenCaptureIntent())
    }
}
