package systems.ming.assistant

import android.content.Context
import android.graphics.Matrix
import android.graphics.RectF
import android.graphics.drawable.Drawable
import android.view.GestureDetector
import android.view.MotionEvent
import android.view.ScaleGestureDetector
import androidx.appcompat.widget.AppCompatImageView

/** Bounded image preview. Swiping changes images only at the fitted scale. */
internal class MingImageView(context: Context) : AppCompatImageView(context) {
    var onSwipe: ((Int) -> Unit)? = null
    private val transform = Matrix()
    private var zoom = 1f
    private var scaledDuringGesture = false

    private val scaler = ScaleGestureDetector(context, object : ScaleGestureDetector.SimpleOnScaleGestureListener() {
        override fun onScale(detector: ScaleGestureDetector): Boolean {
            scaledDuringGesture = true
            scaleTo((zoom * detector.scaleFactor).coerceIn(1f, 6f), detector.focusX, detector.focusY)
            return true
        }
    })
    private val gestures = GestureDetector(context, object : GestureDetector.SimpleOnGestureListener() {
        override fun onDown(event: MotionEvent) = true

        override fun onSingleTapConfirmed(event: MotionEvent): Boolean = performClick()

        override fun onDoubleTap(event: MotionEvent): Boolean {
            if (zoom > 1.01f) fit() else scaleTo(2.5f, event.x, event.y)
            return true
        }

        override fun onScroll(first: MotionEvent?, current: MotionEvent, distanceX: Float, distanceY: Float): Boolean {
            if (zoom <= 1f || scaler.isInProgress) return false
            transform.postTranslate(-distanceX, -distanceY)
            constrain()
            return true
        }

        override fun onFling(first: MotionEvent?, current: MotionEvent, velocityX: Float, velocityY: Float): Boolean {
            if (first == null || scaledDuringGesture || zoom > 1.01f) return false
            val dx = current.x - first.x
            val dy = current.y - first.y
            if (kotlin.math.abs(dx) < 64 * resources.displayMetrics.density || kotlin.math.abs(dx) <= kotlin.math.abs(dy)) return false
            onSwipe?.invoke(if (dx < 0) 1 else -1)
            return true
        }
    })

    init {
        scaleType = ScaleType.MATRIX
        minimumHeight = (240 * resources.displayMetrics.density).toInt()
        isClickable = true
    }

    override fun onSizeChanged(width: Int, height: Int, oldWidth: Int, oldHeight: Int) {
        super.onSizeChanged(width, height, oldWidth, oldHeight)
        fit()
    }

    override fun setImageDrawable(drawable: Drawable?) {
        super.setImageDrawable(drawable)
        post { fit() }
    }

    private fun imageBounds(): RectF? = drawable?.takeIf { it.intrinsicWidth > 0 && it.intrinsicHeight > 0 }
        ?.let { RectF(0f, 0f, it.intrinsicWidth.toFloat(), it.intrinsicHeight.toFloat()) }

    private fun fit() {
        val bounds = imageBounds() ?: return
        if (width == 0 || height == 0) return
        transform.setRectToRect(bounds, RectF(0f, 0f, width.toFloat(), height.toFloat()), Matrix.ScaleToFit.CENTER)
        zoom = 1f
        imageMatrix = transform
    }

    private fun scaleTo(next: Float, x: Float, y: Float) {
        transform.postScale(next / zoom, next / zoom, x, y)
        zoom = next
        constrain()
    }

    private fun constrain() {
        val bounds = imageBounds() ?: return
        transform.mapRect(bounds)
        val dx = when {
            bounds.width() <= width -> (width - bounds.width()) / 2 - bounds.left
            bounds.left > 0 -> -bounds.left
            bounds.right < width -> width - bounds.right
            else -> 0f
        }
        val dy = when {
            bounds.height() <= height -> (height - bounds.height()) / 2 - bounds.top
            bounds.top > 0 -> -bounds.top
            bounds.bottom < height -> height - bounds.bottom
            else -> 0f
        }
        transform.postTranslate(dx, dy)
        imageMatrix = transform
    }

    override fun onTouchEvent(event: MotionEvent): Boolean {
        if (event.actionMasked == MotionEvent.ACTION_DOWN) scaledDuringGesture = false
        parent?.requestDisallowInterceptTouchEvent(true)
        scaler.onTouchEvent(event)
        gestures.onTouchEvent(event)
        return true
    }

    override fun performClick(): Boolean = super.performClick()
}
