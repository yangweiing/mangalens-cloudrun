package com.mangalens.floating

import android.app.Activity
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.graphics.Bitmap
import android.graphics.Color
import android.graphics.PixelFormat
import android.hardware.display.DisplayManager
import android.hardware.display.VirtualDisplay
import android.media.ImageReader
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.text.SpannableStringBuilder
import android.text.Spanned
import android.text.style.ForegroundColorSpan
import android.util.DisplayMetrics
import android.util.TypedValue
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.WindowManager
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import androidx.core.app.NotificationCompat
import java.io.ByteArrayOutputStream
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.math.abs

class OverlayService : Service() {

    companion object {
        const val ACTION_START = "com.mangalens.floating.START"
        const val ACTION_STOP = "com.mangalens.floating.STOP"
        const val EXTRA_RESULT_CODE = "result_code"
        const val EXTRA_RESULT_DATA = "result_data"

        private const val CHANNEL_ID = "mangalens_overlay"
        private const val NOTIF_ID = 1001

        @Volatile
        var isRunning: Boolean = false
            private set
    }

    private lateinit var windowManager: WindowManager
    private val mainHandler = Handler(Looper.getMainLooper())
    private val worker = Executors.newSingleThreadExecutor()
    private val isBusy = AtomicBoolean(false)

    private var mediaProjection: MediaProjection? = null
    private var virtualDisplay: VirtualDisplay? = null
    private var imageReader: ImageReader? = null
    private var captureW = 0
    private var captureH = 0
    private var screenW = 0
    private var screenH = 0
    private var screenDpi = 0

    private var ballView: TextView? = null
    private var ballParams: WindowManager.LayoutParams? = null

    private var panelView: LinearLayout? = null
    private var panelParams: WindowManager.LayoutParams? = null
    private var panelTitleView: TextView? = null
    private var panelTextView: TextView? = null
    private var lastTranslatedText: String = ""

    private val projectionCallback = object : MediaProjection.Callback() {
        override fun onStop() {
            mainHandler.post {
                Toast.makeText(this@OverlayService, "录屏权限已停止，悬浮球已关闭", Toast.LENGTH_SHORT).show()
                stopSelf()
            }
        }
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        windowManager = getSystemService(Context.WINDOW_SERVICE) as WindowManager
        initMetrics()
        createNotificationChannel()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            stopSelf()
            return START_NOT_STICKY
        }

        val resultCode = intent?.getIntExtra(EXTRA_RESULT_CODE, Activity.RESULT_CANCELED)
            ?: Activity.RESULT_CANCELED
        val resultData: Intent? = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            intent?.getParcelableExtra(EXTRA_RESULT_DATA, Intent::class.java)
        } else {
            @Suppress("DEPRECATION")
            intent?.getParcelableExtra(EXTRA_RESULT_DATA)
        }

        if (resultCode != Activity.RESULT_OK || resultData == null) {
            stopSelf()
            return START_NOT_STICKY
        }

        val notif = buildNotification()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(
                NOTIF_ID,
                notif,
                ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION
            )
        } else {
            startForeground(NOTIF_ID, notif)
        }

        setupMediaProjection(resultCode, resultData)
        showFloatingBall()
        isRunning = true
        return START_NOT_STICKY
    }

    override fun onDestroy() {
        isRunning = false
        removePanel()
        removeBall()
        releaseMediaProjection()
        worker.shutdownNow()
        super.onDestroy()
    }

    private fun initMetrics() {
        val dm = DisplayMetrics()
        @Suppress("DEPRECATION")
        windowManager.defaultDisplay.getRealMetrics(dm)
        screenW = dm.widthPixels
        screenH = dm.heightPixels
        screenDpi = dm.densityDpi

        val maxW = 1080
        if (screenW > maxW) {
            val scale = maxW.toFloat() / screenW.toFloat()
            captureW = maxW
            captureH = (screenH * scale).toInt()
        } else {
            captureW = screenW
            captureH = screenH
        }
    }

    private fun setupMediaProjection(resultCode: Int, data: Intent) {
        releaseMediaProjection()
        val mgr = getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
        val mp = mgr.getMediaProjection(resultCode, data) ?: run {
            Toast.makeText(this, "无法获取截屏权限", Toast.LENGTH_SHORT).show()
            stopSelf()
            return
        }
        mp.registerCallback(projectionCallback, mainHandler)

        val reader = ImageReader.newInstance(captureW, captureH, PixelFormat.RGBA_8888, 2)
        val vd = mp.createVirtualDisplay(
            "MangaLensCapture",
            captureW,
            captureH,
            screenDpi,
            DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR,
            reader.surface,
            null,
            mainHandler
        )
        mediaProjection = mp
        imageReader = reader
        virtualDisplay = vd
    }

    private fun releaseMediaProjection() {
        try {
            virtualDisplay?.release()
        } catch (_: Exception) {
        }
        virtualDisplay = null

        try {
            imageReader?.close()
        } catch (_: Exception) {
        }
        imageReader = null

        try {
            mediaProjection?.unregisterCallback(projectionCallback)
            mediaProjection?.stop()
        } catch (_: Exception) {
        }
        mediaProjection = null
    }

    private fun overlayWindowType(): Int =
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY
        } else {
            @Suppress("DEPRECATION")
            WindowManager.LayoutParams.TYPE_PHONE
        }

    private fun dp(v: Int): Int =
        TypedValue.applyDimension(
            TypedValue.COMPLEX_UNIT_DIP,
            v.toFloat(),
            resources.displayMetrics
        ).toInt()

    private fun statusBarHeight(): Int {
        val resId = resources.getIdentifier("status_bar_height", "dimen", "android")
        return if (resId > 0) resources.getDimensionPixelSize(resId) else dp(28)
    }

    private fun showFloatingBall() {
        if (ballView != null) return

        val size = dp(48)
        val tv = TextView(this).apply {
            text = "译"
            setTextColor(Color.parseColor("#FFB35C"))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 17f)
            gravity = Gravity.CENTER
            setBackgroundResource(R.drawable.bg_floating_ball)
            elevation = dp(6).toFloat()
        }

        val params = WindowManager.LayoutParams(
            size,
            size,
            overlayWindowType(),
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
                WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN,
            PixelFormat.TRANSLUCENT
        ).apply {
            gravity = Gravity.TOP or Gravity.START
            x = screenW - size - dp(12)
            y = (screenH * 0.42f).toInt()
        }

        var downRawX = 0f
        var downRawY = 0f
        var startX = 0
        var startY = 0
        var downTime = 0L
        var dragged = false

        tv.setOnTouchListener { _, event ->
            when (event.action) {
                MotionEvent.ACTION_DOWN -> {
                    downRawX = event.rawX
                    downRawY = event.rawY
                    startX = params.x
                    startY = params.y
                    downTime = System.currentTimeMillis()
                    dragged = false
                    true
                }
                MotionEvent.ACTION_MOVE -> {
                    val dx = (event.rawX - downRawX).toInt()
                    val dy = (event.rawY - downRawY).toInt()
                    if (abs(dx) > dp(6) || abs(dy) > dp(6)) {
                        dragged = true
                    }
                    if (dragged) {
                        params.x = (startX + dx).coerceIn(0, screenW - size)
                        params.y = (startY + dy).coerceIn(statusBarHeight(), screenH - size - dp(24))
                        windowManager.updateViewLayout(tv, params)
                    }
                    true
                }
                MotionEvent.ACTION_UP -> {
                    val elapsed = System.currentTimeMillis() - downTime
                    if (!dragged && elapsed < 350) {
                        triggerCaptureAndTranslate()
                    }
                    true
                }
                else -> false
            }
        }

        windowManager.addView(tv, params)
        ballView = tv
        ballParams = params
    }

    private fun removeBall() {
        ballView?.let {
            try {
                windowManager.removeView(it)
            } catch (_: Exception) {
            }
        }
        ballView = null
        ballParams = null
    }

    private fun triggerCaptureAndTranslate() {
        if (!isBusy.compareAndSet(false, true)) return

        removePanel()
        ballView?.visibility = View.INVISIBLE

        mainHandler.postDelayed({
            worker.execute {
                val jpeg = captureScreenJpeg()
                mainHandler.post {
                    ballView?.visibility = View.VISIBLE
                    ballView?.text = "…"
                }

                if (jpeg == null) {
                    mainHandler.post {
                        ballView?.text = "译"
                        isBusy.set(false)
                        showTranslationPanel("截屏失败，请再点一次悬浮球", null, isError = true)
                    }
                    return@execute
                }

                val url = Prefs.getServerUrl(this)
                val token = Prefs.getAccessToken(this)
                val lang = Prefs.getLang(this)
                val res = TranslatorClient.translate(url, token, lang, jpeg)

                mainHandler.post {
                    ballView?.text = "译"
                    isBusy.set(false)
                    showTranslationPanel(res.text, res.elapsedSec, isError = !res.ok)
                }
            }
        }, 120L)
    }

    private fun captureScreenJpeg(): ByteArray? {
        val reader = imageReader ?: return null
        var image = reader.acquireLatestImage()
        var attempts = 0
        while (image == null && attempts < 5) {
            try {
                Thread.sleep(60)
            } catch (_: InterruptedException) {
                return null
            }
            image = reader.acquireLatestImage()
            attempts++
        }
        val img = image ?: return null

        return try {
            val plane = img.planes[0]
            val buffer = plane.buffer
            val pixelStride = plane.pixelStride
            val rowStride = plane.rowStride
            val rowPadding = rowStride - pixelStride * img.width

            val rawBmp = Bitmap.createBitmap(
                img.width + rowPadding / pixelStride,
                img.height,
                Bitmap.Config.ARGB_8888
            )
            rawBmp.copyPixelsFromBuffer(buffer)

            val cropped = if (rowPadding > 0) {
                Bitmap.createBitmap(rawBmp, 0, 0, img.width, img.height).also { rawBmp.recycle() }
            } else {
                rawBmp
            }

            val baos = ByteArrayOutputStream()
            cropped.compress(Bitmap.CompressFormat.JPEG, 82, baos)
            cropped.recycle()
            baos.toByteArray()
        } catch (_: Exception) {
            null
        } finally {
            try {
                img.close()
            } catch (_: Exception) {
            }
        }
    }

    private fun formatTranslationText(raw: String): CharSequence {
        val ssb = SpannableStringBuilder()
        val lines = raw.lines()
        val highlightColor = Color.parseColor("#FFB35C")

        lines.forEachIndexed { idx, line ->
            val start = ssb.length
            ssb.append(line)
            val endBracket = line.indexOf('】')
            if (endBracket > 0 && endBracket <= 12) {
                ssb.setSpan(
                    ForegroundColorSpan(highlightColor),
                    start,
                    start + endBracket + 1,
                    Spanned.SPAN_EXCLUSIVE_EXCLUSIVE
                )
            }
            if (idx < lines.lastIndex) {
                ssb.append("\n")
            }
        }
        return ssb
    }

    private fun showTranslationPanel(text: String, elapsed: String?, isError: Boolean) {
        removePanel()
        lastTranslatedText = text

        val panelW = (screenW * 0.92f).toInt()
        val maxScrollH = (screenH * 0.34f).toInt()

        val root = object : LinearLayout(this) {
            override fun onTouchEvent(event: MotionEvent): Boolean {
                if (event.action == MotionEvent.ACTION_OUTSIDE) {
                    removePanel()
                    return true
                }
                return super.onTouchEvent(event)
            }
        }.apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundResource(R.drawable.bg_translation_panel)
            setPadding(dp(14), dp(10), dp(14), dp(12))
            elevation = dp(10).toFloat()
        }

        val header = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, 0, 0, dp(8))
        }

        val titleText = if (elapsed != null) "MangaLens · $elapsed" else "MangaLens · 拖动移动"
        val titleTv = TextView(this).apply {
            this.text = titleText
            setTextColor(Color.parseColor("#9BA3B4"))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 12f)
            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
        }

        val copyBtn = TextView(this).apply {
            this.text = "复制"
            setTextColor(Color.parseColor("#D5DCEB"))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 12f)
            setPadding(dp(10), dp(4), dp(10), dp(4))
            setOnClickListener {
                val cm = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                cm.setPrimaryClip(ClipData.newPlainText("MangaLens", lastTranslatedText))
                Toast.makeText(this@OverlayService, "已复制译文", Toast.LENGTH_SHORT).show()
            }
        }

        val closeBtn = TextView(this).apply {
            this.text = "✕"
            setTextColor(Color.parseColor("#FFFFFF"))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 15f)
            setPadding(dp(10), dp(2), dp(4), dp(2))
            setOnClickListener { removePanel() }
        }

        header.addView(titleTv)
        if (!isError) header.addView(copyBtn)
        header.addView(closeBtn)

        val contentTv = TextView(this).apply {
            this.text = if (isError) text else formatTranslationText(text)
            setTextColor(if (isError) Color.parseColor("#FF7B7B") else Color.parseColor("#F5F7FA"))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 15f)
            setLineSpacing(dp(4).toFloat(), 1.0f)
        }

        val scrollView = object : ScrollView(this) {
            override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
                val maxSpec = MeasureSpec.makeMeasureSpec(maxScrollH, MeasureSpec.AT_MOST)
                super.onMeasure(widthMeasureSpec, maxSpec)
            }
        }.apply {
            isVerticalScrollBarEnabled = true
            addView(contentTv)
        }

        root.addView(header)
        root.addView(scrollView)

        val params = WindowManager.LayoutParams(
            panelW,
            WindowManager.LayoutParams.WRAP_CONTENT,
            overlayWindowType(),
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
                WindowManager.LayoutParams.FLAG_WATCH_OUTSIDE_TOUCH or
                WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN,
            PixelFormat.TRANSLUCENT
        ).apply {
            gravity = Gravity.TOP or Gravity.START
            x = (screenW - panelW) / 2
            y = statusBarHeight() + dp(10)
        }

        // Drag the top header to move the panel anywhere on screen
        var downRawX = 0f
        var downRawY = 0f
        var startX = 0
        var startY = 0
        header.setOnTouchListener { _, event ->
            when (event.action) {
                MotionEvent.ACTION_DOWN -> {
                    downRawX = event.rawX
                    downRawY = event.rawY
                    startX = params.x
                    startY = params.y
                    true
                }
                MotionEvent.ACTION_MOVE -> {
                    params.x = (startX + (event.rawX - downRawX).toInt()).coerceIn(0, screenW - panelW)
                    params.y = (startY + (event.rawY - downRawY).toInt())
                        .coerceIn(statusBarHeight(), screenH - dp(100))
                    windowManager.updateViewLayout(root, params)
                    true
                }
                else -> false
            }
        }

        windowManager.addView(root, params)
        panelView = root
        panelParams = params
        panelTitleView = titleTv
        panelTextView = contentTv
    }

    private fun removePanel() {
        panelView?.let {
            try {
                windowManager.removeView(it)
            } catch (_: Exception) {
            }
        }
        panelView = null
        panelParams = null
        panelTitleView = null
        panelTextView = null
    }

    private fun createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val channel = NotificationChannel(
                CHANNEL_ID,
                "MangaLens 悬浮翻译",
                NotificationManager.IMPORTANCE_LOW
            )
            val nm = getSystemService(NotificationManager::class.java)
            nm.createNotificationChannel(channel)
        }
    }

    private fun buildNotification(): Notification {
        val stopIntent = Intent(this, OverlayService::class.java).apply { action = ACTION_STOP }
        val stopPi = PendingIntent.getService(
            this,
            1,
            stopIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        val openIntent = Intent(this, MainActivity::class.java)
        val openPi = PendingIntent.getActivity(
            this,
            0,
            openIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle("MangaLens 悬浮球运行中")
            .setContentText("在 X 里点悬浮球即可翻译，点击可打开设置")
            .setSmallIcon(android.R.drawable.ic_menu_search)
            .setOngoing(true)
            .setContentIntent(openPi)
            .addAction(0, "停止悬浮球", stopPi)
            .build()
    }
}
