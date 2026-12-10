package ati.app

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.content.res.Configuration
import android.graphics.Bitmap
import android.graphics.Matrix
import android.graphics.RectF
import android.graphics.SurfaceTexture
import android.hardware.camera2.CameraAccessException
import android.hardware.camera2.CameraCaptureSession
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraDevice
import android.hardware.camera2.CameraManager
import android.hardware.camera2.CaptureRequest
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.HandlerThread
import android.os.Looper
import android.os.SystemClock
import android.text.InputType
import android.util.Base64
import android.util.Size
import android.view.Surface
import android.view.TextureView
import android.view.View
import android.view.Gravity
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.view.WindowManager
import android.view.inputmethod.EditorInfo
import android.view.inputmethod.InputMethodManager
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import ati.core.llm.CancelToken
import ati.core.llm.LlmImage
import ati.core.llm.LlmProvider
import ati.core.llm.LlmProviderError
import ati.core.look.CameraWatch
import ati.core.look.Glance
import ati.core.look.LookResult
import ati.core.look.Looker
import ati.core.look.WatchRules
import ati.core.look.thumbnail
import java.io.ByteArrayOutputStream
import java.time.LocalDate
import java.time.LocalTime
import java.time.format.DateTimeFormatter
import java.util.Locale
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors

/**
 * 「摄像头」（B2）：打开摄像头给她看。用户 2026-12-09 同意加「相机」权限，条件是：
 * 只在这一页开着时用、画面一直看得见、离开就关、不录像不存照片。
 *
 * - 用户点「开始给她看」才问相机权限、才打开摄像头；画面一直显示在这一页上，开着的时候屏幕不灭。
 * - 每隔一段（[WatchRules]）取一下画面上那一刻的样子：和上一眼差不多、她睡着了、暂停了就跳过；
 *   不然缩小成一张 JPEG，交给一次单独的看图调用（[Looker.glance]，没有任何动作可用），描述交给她（[AtiApp.Brain.glanced]）。
 *   说不说话、说什么由她决定。
 * - 离开这一页（包括锁屏、切到别的应用）、点「停」、到了上限、连着看不成，摄像头马上关。
 * - 画面只在内存里：看完就丢，不存盘、不进日志。日志只记开关、次数、毫秒。
 *
 * 不用别的库：只用安卓自带的 camera2。
 */
class CameraActivity : Activity() {

    private val app: AtiApp get() = application as AtiApp
    private val log by lazy { app.logs.logger("ati.camera") }
    private val handler = Handler(Looper.getMainLooper())

    private lateinit var content: LinearLayout
    private lateinit var visionLine: TextView
    private lateinit var statusLine: TextView
    private lateinit var nextLine: TextView
    private lateinit var lastLine: TextView
    private lateinit var todayLine: TextView
    private lateinit var intervalLine: TextView
    private lateinit var intervalInput: EditText
    private lateinit var dailyLine: TextView
    private lateinit var maxLine: TextView
    private lateinit var skipLine: TextView
    private lateinit var startButton: View
    private lateinit var stopButton: View
    private lateinit var switchButton: View
    private lateinit var preview: FittedTexture

    // ---- 摄像头（camera2）：回调在自己的线程上，改界面一律转回主线程 ----
    private var cameraThread: HandlerThread? = null
    private var cameraHandler: Handler? = null
    private var device: CameraDevice? = null
    private var session: CameraCaptureSession? = null
    private var bufferSize: Size? = null
    private var sensorDegrees = 90

    /** 这一次「开着给她看」；没开时是 null */
    private var watch: CameraWatch? = null
    private var vision: LlmProvider? = null
    private var inflight: CancelToken? = null
    private var worker: ExecutorService? = null

    /** 连着几眼没看成 */
    private var errors = 0

    private val clock = DateTimeFormatter.ofPattern("HH:mm:ss")

    private val tick = object : Runnable {
        override fun run() {
            step()
            if (watch != null) handler.postDelayed(this, TICK_MS)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val (page, column) = settingsPage(getString(R.string.camera_title))
        content = column
        setContentView(page)
        build()
        log.info("打开了「摄像头」页")
    }

    override fun onResume() {
        super.onResume()
        refresh()
    }

    override fun onPause() {
        // 离开这一页（锁屏、切走、按返回）就关：用户同意相机权限的条件
        if (watch != null || device != null) stop(getString(R.string.camera_left_page))
        super.onPause()
    }

    override fun onDestroy() {
        if (watch != null || device != null) stop(getString(R.string.camera_left_page))
        worker?.shutdownNow()
        super.onDestroy()
    }

    private fun build() {
        content.addView(textLine(getString(R.string.camera_intro), 13f, R.color.ati_dim))
        content.addView(spacer(14))
        visionLine = textLine("", 13f, R.color.ati_dim)
        content.addView(visionLine)
        content.addView(spacer(8))
        content.addView(buttonRow(textButton(getString(R.string.show_vision_open), 13f) {
            startActivity(Intent(this, VisionActivity::class.java))
        }))

        content.addView(spacer(18))
        statusLine = textLine(getString(R.string.camera_off), 15f, R.color.ati_text)
        content.addView(statusLine)
        content.addView(spacer(10))
        startButton = textButton(getString(R.string.camera_start)) { start() }
        stopButton = textButton(getString(R.string.camera_stop)) { stop(getString(R.string.camera_stopped_by_user)) }
        switchButton = textButton(getString(R.string.camera_switch), 13f) { switchCamera() }
        content.addView(buttonRow(startButton, stopButton, switchButton))
        content.addView(spacer(10))

        preview = FittedTexture(this).apply {
            visibility = View.GONE
            surfaceTextureListener = object : TextureView.SurfaceTextureListener {
                override fun onSurfaceTextureAvailable(surface: SurfaceTexture, width: Int, height: Int) = startPreview()
                override fun onSurfaceTextureSizeChanged(surface: SurfaceTexture, width: Int, height: Int) = turnPreview()
                override fun onSurfaceTextureDestroyed(surface: SurfaceTexture): Boolean = true
                override fun onSurfaceTextureUpdated(surface: SurfaceTexture) {}
            }
        }
        content.addView(preview, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply { gravity = Gravity.CENTER_HORIZONTAL })
        content.addView(spacer(8))
        nextLine = textLine("", 13f, R.color.ati_dim)
        content.addView(nextLine)
        content.addView(spacer(4))
        lastLine = textLine("", 13f, R.color.ati_dim)
        content.addView(lastLine)
        content.addView(spacer(4))
        todayLine = textLine("", 13f, R.color.ati_dim)
        content.addView(todayLine)

        content.addView(spacer(24))
        content.addView(textLine(getString(R.string.camera_section_rules), 16f, R.color.ati_text))
        content.addView(spacer(8))
        intervalLine = textLine("", 13f, R.color.ati_dim)
        content.addView(intervalLine)
        content.addView(spacer(6))
        content.addView(buttonRow(
            textButton(getString(R.string.camera_interval_less), 13f) { stepInterval(-1) },
            textButton(getString(R.string.camera_interval_more), 13f) { stepInterval(1) },
        ))
        content.addView(spacer(6))
        intervalInput = inputBox("${WatchRules.MIN_INTERVAL_SECONDS}–${WatchRules.MAX_INTERVAL_SECONDS}").apply {
            inputType = InputType.TYPE_CLASS_NUMBER
            imeOptions = EditorInfo.IME_ACTION_DONE
            setText(secondsText(app.prefs.watchRules.intervalSeconds))
            setOnEditorActionListener { _, action, _ ->
                if (action == EditorInfo.IME_ACTION_DONE) {
                    applyTypedInterval()
                    true
                } else {
                    false
                }
            }
        }
        content.addView(LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            addView(
                textLine(getString(R.string.camera_interval_type, WatchRules.MIN_INTERVAL_SECONDS, WatchRules.MAX_INTERVAL_SECONDS), 13f, R.color.ati_dim),
                LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f),
            )
            addView(intervalInput, LinearLayout.LayoutParams(dp(96), WRAP_CONTENT))
            addView(textButton(getString(R.string.camera_interval_apply), 13f) { applyTypedInterval() })
        }, MATCH_PARENT, WRAP_CONTENT)
        content.addView(spacer(12))
        dailyLine = textLine("", 13f, R.color.ati_dim)
        content.addView(dailyLine)
        content.addView(spacer(6))
        content.addView(buttonRow(
            textButton(getString(R.string.camera_daily_less), 13f) { changeRules { it.copy(dailyLimit = (it.dailyLimit - DAILY_STEP).coerceAtLeast(DAILY_STEP)) } },
            textButton(getString(R.string.camera_daily_more), 13f) { changeRules { it.copy(dailyLimit = (it.dailyLimit + DAILY_STEP).coerceAtMost(WatchRules.MAX_DAILY_GLANCES)) } },
        ))
        content.addView(spacer(12))
        maxLine = textLine("", 13f, R.color.ati_dim)
        content.addView(maxLine)
        content.addView(spacer(6))
        content.addView(buttonRow(
            textButton(getString(R.string.camera_max_less), 13f) { changeRules { it.copy(maxMinutes = (it.maxMinutes - MINUTES_STEP).coerceAtLeast(WatchRules.MIN_MAX_MINUTES)) } },
            textButton(getString(R.string.camera_max_more), 13f) { changeRules { it.copy(maxMinutes = (it.maxMinutes + MINUTES_STEP).coerceAtMost(WatchRules.MAX_MAX_MINUTES)) } },
        ))
        content.addView(spacer(12))
        skipLine = textLine("", 13f, R.color.ati_dim)
        content.addView(skipLine)
        content.addView(spacer(6))
        content.addView(buttonRow(textButton(getString(R.string.camera_skip_toggle), 13f) {
            changeRules { it.copy(skipSimilar = !it.skipSimilar) }
        }))
    }

    private fun today(): String = LocalDate.now().toString()

    private fun now(): Long = SystemClock.elapsedRealtime()

    private fun say(text: String, color: Int) {
        lastLine.text = text
        lastLine.setTextColor(getColor(color))
    }

    private fun refresh() {
        val choice = app.prefs.visionChoice()
        visionLine.text = getString(R.string.camera_vision_line, describeVision(choice))
        visionLine.setTextColor(getColor(if (choice == null) R.color.ati_warn else R.color.ati_dim))
        val rules = app.prefs.watchRules
        val used = app.prefs.glancesOn(today())
        intervalLine.text = getString(R.string.camera_interval_line, rules.intervalSeconds)
        dailyLine.text = getString(R.string.camera_daily_line, rules.dailyLimit, used)
        maxLine.text = getString(R.string.camera_max_line, rules.maxMinutes)
        skipLine.text = getString(if (rules.skipSimilar) R.string.camera_skip_on else R.string.camera_skip_off)
        todayLine.text = getString(R.string.camera_today, used, rules.dailyLimit)
        val running = watch
        if (running == null) {
            statusLine.text = getString(R.string.camera_off)
            statusLine.setTextColor(getColor(R.color.ati_text))
            nextLine.text = ""
        } else {
            val minutes = (running.elapsedMs(now()) / 60_000).toInt()
            val opened = if (minutes < 1) getString(R.string.camera_minutes_short) else getString(R.string.camera_minutes, minutes)
            statusLine.text = getString(R.string.camera_on, opened, running.looks, running.skips)
            statusLine.setTextColor(getColor(R.color.ati_error))
            nextLine.text = if (inflight != null) getString(R.string.camera_looking)
            else getString(R.string.camera_next, ((running.msUntilDue(now()) + 999) / 1000).toInt())
        }
        startButton.visibility = if (running == null && device == null) View.VISIBLE else View.GONE
        stopButton.visibility = if (running != null || device != null) View.VISIBLE else View.GONE
        switchButton.visibility = if (hasBothFacings()) View.VISIBLE else View.GONE
    }

    private fun changeRules(change: (WatchRules) -> WatchRules) {
        val next = try {
            change(app.prefs.watchRules)
        } catch (_: IllegalArgumentException) {
            return
        }
        app.prefs.watchRules = next
        watch?.rules = next
        intervalInput.setText(secondsText(next.intervalSeconds))
        log.info("摄像头的规矩改了：每 ${next.intervalSeconds} 秒，每天 ${next.dailyLimit} 眼，一次 ${next.maxMinutes} 分钟，跳过没变的：${next.skipSimilar}")
        refresh()
    }

    /** 用户在框里自己填的间隔：范围外的不认，框里放回现在的数。 */
    private fun applyTypedInterval() {
        val typed = WatchRules.parseInterval(intervalInput.text.toString())
        getSystemService(InputMethodManager::class.java)?.hideSoftInputFromWindow(intervalInput.windowToken, 0)
        intervalInput.clearFocus()
        val bad = getString(R.string.camera_interval_bad, WatchRules.MIN_INTERVAL_SECONDS, WatchRules.MAX_INTERVAL_SECONDS)
        if (typed == null) {
            intervalInput.setText(secondsText(app.prefs.watchRules.intervalSeconds))
            say(bad, R.color.ati_warn)
            return
        }
        // 上一次填错的提示，这次填对了就收掉（别的提示不动）
        if (lastLine.text.toString() == bad) lastLine.text = ""
        changeRules { it.copy(intervalSeconds = typed) }
    }

    /** 不跟着系统语言换数字的写法：读回来时要原样认得 */
    private fun secondsText(seconds: Int): String = String.format(Locale.ROOT, "%d", seconds)

    private fun stepInterval(direction: Int) {
        val steps = WatchRules.INTERVAL_STEPS
        val current = app.prefs.watchRules.intervalSeconds
        // 自己填过不在档上的数（比如 37）时，往两边最近的一档走
        val next = if (direction < 0) {
            steps.lastOrNull { it < current } ?: steps.first()
        } else {
            steps.firstOrNull { it > current } ?: steps.last()
        }
        changeRules { it.copy(intervalSeconds = next) }
    }

    // ---- 开、关 ----

    private fun start() {
        if (watch != null || device != null) return
        if (app.brain == null) {
            say(getString(R.string.camera_not_running), R.color.ati_warn)
            return
        }
        val provider = try {
            buildVision(app)
        } catch (error: LlmProviderError) {
            say(getString(R.string.camera_vision_broken, error.message), R.color.ati_error)
            return
        }
        if (provider == null) {
            say(getString(R.string.camera_need_vision), R.color.ati_warn)
            return
        }
        vision = provider
        if (checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) {
            log.info("向用户要相机权限")
            requestPermissions(arrayOf(Manifest.permission.CAMERA), REQUEST_CAMERA)
            return
        }
        openCamera()
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode != REQUEST_CAMERA) return
        if (grantResults.firstOrNull() == PackageManager.PERMISSION_GRANTED) {
            log.info("用户给了相机权限")
            start()
        } else {
            log.info("用户没给相机权限")
            say(getString(R.string.camera_denied), R.color.ati_warn)
        }
    }

    private fun cameraManager(): CameraManager = getSystemService(CameraManager::class.java)

    private fun facingOf(id: String): Int? = try {
        cameraManager().getCameraCharacteristics(id).get(CameraCharacteristics.LENS_FACING)
    } catch (_: Exception) {
        null
    }

    private fun hasBothFacings(): Boolean = try {
        val facings = cameraManager().cameraIdList.mapNotNull { facingOf(it) }.toSet()
        CameraCharacteristics.LENS_FACING_BACK in facings && CameraCharacteristics.LENS_FACING_FRONT in facings
    } catch (_: Exception) {
        false
    }

    /** 选哪个摄像头：照用户选的前后；没有就用随便一个。 */
    private fun chooseCamera(): String? {
        val ids = try {
            cameraManager().cameraIdList.toList()
        } catch (_: Exception) {
            return null
        }
        val wanted = if (app.prefs.cameraFront) CameraCharacteristics.LENS_FACING_FRONT else CameraCharacteristics.LENS_FACING_BACK
        return ids.firstOrNull { facingOf(it) == wanted } ?: ids.firstOrNull()
    }

    @SuppressLint("MissingPermission") // 上面 start() 里已经确认有相机权限
    private fun openCamera() {
        if (checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) return
        val id = chooseCamera()
        if (id == null) {
            say(getString(R.string.camera_no_camera), R.color.ati_warn)
            return
        }
        val characteristics = cameraManager().getCameraCharacteristics(id)
        bufferSize = chooseSize(characteristics)
        sensorDegrees = characteristics.get(CameraCharacteristics.SENSOR_ORIENTATION) ?: 90
        preview.visibility = View.VISIBLE
        layoutPreview()
        val size = bufferSize ?: return

        val thread = HandlerThread("ati-camera").also { it.start() }
        cameraThread = thread
        val cameraHandler = Handler(thread.looper)
        this.cameraHandler = cameraHandler
        try {
            cameraManager().openCamera(id, object : CameraDevice.StateCallback() {
                override fun onOpened(camera: CameraDevice) {
                    handler.post {
                        if (isFinishing || isDestroyed || cameraThread !== thread) {
                            camera.close()
                            return@post
                        }
                        device = camera
                        startPreview()
                    }
                }

                override fun onDisconnected(camera: CameraDevice) {
                    camera.close()
                    handler.post { if (device === camera) stop(getString(R.string.camera_broken, "断开了")) }
                }

                override fun onError(camera: CameraDevice, error: Int) {
                    camera.close()
                    handler.post { if (device === camera || device == null) stop(getString(R.string.camera_broken, "错误 $error")) }
                }
            }, cameraHandler)
            log.info("打开摄像头（${if (facingOf(id) == CameraCharacteristics.LENS_FACING_FRONT) "前面" else "后面"}的，${size.width}×${size.height}）")
        } catch (error: CameraAccessException) {
            stop(getString(R.string.camera_broken, error.reason.toString()))
        } catch (error: SecurityException) {
            stop(getString(R.string.camera_denied))
        }
        refresh()
    }

    override fun onConfigurationChanged(newConfig: Configuration) {
        super.onConfigurationChanged(newConfig)
        if (device != null) layoutPreview()
    }

    /** 屏幕现在转了几度（0、90、180、270）。 */
    private fun screenDegrees(): Int {
        val rotation = if (Build.VERSION.SDK_INT >= 30) {
            display?.rotation ?: Surface.ROTATION_0
        } else {
            @Suppress("DEPRECATION")
            windowManager.defaultDisplay.rotation
        }
        return rotation * 90
    }

    /** 画面那一块的高度：照摄像头画面这时候看上去的宽高比（传感器横着装、手机竖着拿时，宽高对调）。 */
    private fun layoutPreview() {
        val size = bufferSize ?: return
        val sideways = (sensorDegrees + screenDegrees()) % 180 != 0
        val (shownWidth, shownHeight) = if (sideways) size.height to size.width else size.width to size.height
        preview.aspect = shownWidth to shownHeight
        preview.requestLayout()
        preview.post { turnPreview() }
    }

    /**
     * 手机横过来时，摄像头送来的画面要转一下才是正的（竖着拿时系统已经转好了）。
     * 照安卓官方 camera2 示例的做法；取给她看的那一帧（getBitmap）也照这样转过的。
     */
    private fun turnPreview() {
        val size = bufferSize ?: return
        val viewWidth = preview.width.toFloat()
        val viewHeight = preview.height.toFloat()
        if (viewWidth <= 0f || viewHeight <= 0f) return
        val rotation = screenDegrees() / 90
        val matrix = Matrix()
        val viewRect = RectF(0f, 0f, viewWidth, viewHeight)
        val centerX = viewRect.centerX()
        val centerY = viewRect.centerY()
        if (rotation == Surface.ROTATION_90 || rotation == Surface.ROTATION_270) {
            val bufferRect = RectF(0f, 0f, size.height.toFloat(), size.width.toFloat())
            bufferRect.offset(centerX - bufferRect.centerX(), centerY - bufferRect.centerY())
            matrix.setRectToRect(viewRect, bufferRect, Matrix.ScaleToFit.FILL)
            val scale = maxOf(viewHeight / size.height, viewWidth / size.width)
            matrix.postScale(scale, scale, centerX, centerY)
            matrix.postRotate(90f * (rotation - 2), centerX, centerY)
        } else if (rotation == Surface.ROTATION_180) {
            matrix.postRotate(180f, centerX, centerY)
        }
        preview.setTransform(matrix)
    }

    /** 画面的大小：4:3、宽不超过 1280 里最大的；没有 4:3 的就取不超过 1280 的最大的。 */
    private fun chooseSize(characteristics: CameraCharacteristics): Size {
        val map = characteristics.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP)
        val sizes = map?.getOutputSizes(SurfaceTexture::class.java)?.toList().orEmpty()
        val fits = sizes.filter { it.width <= MAX_BUFFER && it.height <= MAX_BUFFER }
        val fourThree = fits.filter { it.width * 3 == it.height * 4 }
        return (fourThree.ifEmpty { fits }.ifEmpty { sizes }).maxByOrNull { it.width * it.height } ?: Size(640, 480)
    }

    /** 摄像头开了、画面那块地方也准备好了：开始往画面上出图。 */
    private fun startPreview() {
        val camera = device ?: return
        if (!preview.isAvailable || session != null) return
        val texture = preview.surfaceTexture ?: return
        val size = bufferSize ?: return
        texture.setDefaultBufferSize(size.width, size.height)
        val surface = Surface(texture)
        try {
            @Suppress("DEPRECATION") // 新的写法要安卓 9；这个从安卓 8 起都能用
            camera.createCaptureSession(listOf(surface), object : CameraCaptureSession.StateCallback() {
                override fun onConfigured(configured: CameraCaptureSession) {
                    try {
                        val request = camera.createCaptureRequest(CameraDevice.TEMPLATE_PREVIEW).apply {
                            addTarget(surface)
                            set(CaptureRequest.CONTROL_MODE, CaptureRequest.CONTROL_MODE_AUTO)
                        }
                        configured.setRepeatingRequest(request.build(), null, cameraHandler)
                    } catch (error: Exception) {
                        handler.post { stop(getString(R.string.camera_broken, error.javaClass.simpleName)) }
                        return
                    }
                    handler.post {
                        if (device !== camera) {
                            configured.close()
                            return@post
                        }
                        session = configured
                        began()
                    }
                }

                override fun onConfigureFailed(failed: CameraCaptureSession) {
                    handler.post { stop(getString(R.string.camera_broken, "画面接不上")) }
                }
            }, cameraHandler)
        } catch (error: CameraAccessException) {
            stop(getString(R.string.camera_broken, error.reason.toString()))
        }
    }

    /** 画面出来了：开始计时。换前后摄像头时已经在看了，接着看。 */
    private fun began() {
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        if (watch == null) {
            val rules = app.prefs.watchRules
            watch = CameraWatch(rules, now())
            errors = 0
            app.brain?.cameraOpened(rules.intervalSeconds)
            say("", R.color.ati_dim)
            handler.removeCallbacks(tick)
            handler.postDelayed(tick, TICK_MS)
        }
        refresh()
    }

    /** 只关摄像头（换前后摄像头时用）；「在看」这件事不动。 */
    private fun closeCamera() {
        try {
            session?.close()
        } catch (_: Exception) {
        }
        try {
            device?.close()
        } catch (_: Exception) {
        }
        session = null
        device = null
        cameraThread?.quitSafely()
        cameraThread = null
        cameraHandler = null
    }

    /** 关掉：摄像头、计时、正在看的那一眼都停下。在看的话告诉她（下一次一并说，不单独叫醒她）。 */
    private fun stop(reason: String) {
        val running = watch
        handler.removeCallbacks(tick)
        inflight?.cancel()
        inflight = null
        closeCamera()
        watch = null
        window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        if (::preview.isInitialized) preview.visibility = View.GONE
        if (running != null) {
            log.info("摄像头关了：这一次看了 ${running.looks} 眼，跳过 ${running.skips} 次")
            app.brain?.cameraClosed(reason, running.looks)
        }
        if (::lastLine.isInitialized) {
            say(reason, R.color.ati_dim)
            refresh()
        }
    }

    private fun switchCamera() {
        app.prefs.cameraFront = !app.prefs.cameraFront
        if (device == null) return
        closeCamera()
        openCamera()
    }

    // ---- 每秒走一下：到点了就看一眼 ----

    private fun step() {
        val running = watch ?: return
        if (app.brain == null) {
            stop(getString(R.string.camera_not_running))
            return
        }
        val now = now()
        running.stopReason(now, app.prefs.glancesOn(today()))?.let {
            stop(it)
            return
        }
        if (running.msUntilDue(now) == 0L && session != null) glance(running, now)
        refresh()
    }

    private fun glance(running: CameraWatch, now: Long) {
        val (width, height) = frameSize()
        val frame = preview.getBitmap(width, height) ?: return
        val small = Bitmap.createScaledBitmap(frame, SAMPLE_WIDTH, SAMPLE_HEIGHT, true)
        val pixels = IntArray(SAMPLE_WIDTH * SAMPLE_HEIGHT)
        small.getPixels(pixels, 0, SAMPLE_WIDTH, 0, 0, SAMPLE_WIDTH, SAMPLE_HEIGHT)
        small.recycle()
        val day = today()
        val decision = running.decide(
            now, app.prefs.glancesOn(day), thumbnail(pixels, SAMPLE_WIDTH, SAMPLE_HEIGHT),
            blocked = app.brain?.glanceBlocked(), busy = inflight != null,
        )
        when (decision) {
            is Glance.Stop -> {
                frame.recycle()
                stop(decision.reason)
            }
            is Glance.Skip -> {
                frame.recycle()
                say(getString(R.string.camera_skipped, LocalTime.now().format(clock), decision.reason), R.color.ati_dim)
            }
            Glance.Look -> look(running, frame, now, day)
        }
    }

    private fun look(running: CameraWatch, frame: Bitmap, now: Long, day: String) {
        val provider = vision ?: return
        app.prefs.countGlance(day)
        val facts = running.facts(now)
        val cancel = CancelToken()
        inflight = cancel
        val pool = worker ?: Executors.newSingleThreadExecutor { task -> Thread(task, "ati-camera-look") }.also { worker = it }
        pool.execute {
            val result = try {
                Looker(log).glance(encode(frame), facts, provider, cancel)
            } catch (error: Exception) {
                log.error("摄像头看一眼的时候出错", error)
                LookResult.refused("error", error.javaClass.simpleName)
            } finally {
                frame.recycle()
            }
            handler.post { looked(cancel, result) }
        }
    }

    private fun looked(cancel: CancelToken, result: LookResult) {
        app.brain?.looked()
        if (inflight !== cancel) return // 已经关了：这一眼不交了
        inflight = null
        val event = result.event
        val brain = app.brain
        if (result.ok && event != null && brain != null) {
            errors = 0
            brain.glanced(event)
            say(getString(R.string.camera_looked, LocalTime.now().format(clock)), R.color.ati_ok)
        } else {
            errors++
            say(getString(R.string.camera_failed, LocalTime.now().format(clock), result.message), R.color.ati_error)
            if (errors >= MAX_ERRORS) stop(getString(R.string.camera_too_many_errors, errors))
        }
        refresh()
    }

    /** 交给看图模型的那一帧多大：照画面的宽高比，最长一边 [FRAME_EDGE]。 */
    private fun frameSize(): Pair<Int, Int> {
        val w = preview.width.coerceAtLeast(1)
        val h = preview.height.coerceAtLeast(1)
        return if (w >= h) FRAME_EDGE to maxOf(1, FRAME_EDGE * h / w) else maxOf(1, FRAME_EDGE * w / h) to FRAME_EDGE
    }

    private fun encode(frame: Bitmap): LlmImage {
        val out = ByteArrayOutputStream()
        frame.compress(Bitmap.CompressFormat.JPEG, JPEG_QUALITY, out)
        return LlmImage("image/jpeg", Base64.encodeToString(out.toByteArray(), Base64.NO_WRAP))
    }

    /**
     * 放摄像头画面的那一块：照画面的宽高比定大小，不压扁。
     * 先占满宽；那样太高（横着拿手机时）就按最多占屏幕七成高来，宽跟着缩、放在中间。
     */
    private class FittedTexture(context: android.content.Context) : TextureView(context) {
        var aspect: Pair<Int, Int> = 4 to 3

        override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
            val (aspectWidth, aspectHeight) = aspect
            var width = MeasureSpec.getSize(widthMeasureSpec)
            var height = width * aspectHeight / aspectWidth
            // 屏幕现在多高（转了方向以后这个数已经是新的；窗口的高度要等这一轮排完才变）
            val tallest = (resources.displayMetrics.heightPixels * 0.7).toInt()
            if (height > tallest) {
                height = tallest
                width = height * aspectWidth / aspectHeight
            }
            setMeasuredDimension(width, height)
        }
    }

    private companion object {
        const val REQUEST_CAMERA = 21
        const val TICK_MS = 1000L
        const val MAX_BUFFER = 1280
        const val FRAME_EDGE = 768
        const val JPEG_QUALITY = 80
        const val SAMPLE_WIDTH = 48
        const val SAMPLE_HEIGHT = 48
        const val DAILY_STEP = 50
        const val MINUTES_STEP = 15
        const val MAX_ERRORS = 3
    }
}
