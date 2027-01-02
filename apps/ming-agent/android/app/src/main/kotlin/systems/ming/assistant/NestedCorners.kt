package systems.ming.assistant

import android.graphics.drawable.Drawable
import android.graphics.drawable.GradientDrawable
import android.graphics.drawable.InsetDrawable
import android.graphics.drawable.LayerDrawable
import android.view.View
import android.view.ViewGroup
import java.util.WeakHashMap
import kotlin.math.abs
import kotlin.math.min

internal fun nestedRadius(outer: Float, distance: Float, standalone: Float, shortSide: Float): Float {
    val radius = when {
        distance <= .5f * outer -> outer - distance
        distance <= 1.25f * outer -> .5f * outer
        distance < 2f * outer -> {
            val progress = (distance - 1.25f * outer) / (.75f * outer)
            .5f * outer + (standalone - .5f * outer) * progress
        }
        else -> standalone
    }
    return radius.coerceIn(0f, shortSide / 2f)
}

/** Changes drawable corners after layout. Drawable bounds include native button insets. */
internal class NestedCorners(root: View) {
    private val containers = WeakHashMap<ViewGroup, Float>()
    private val original = WeakHashMap<GradientDrawable, FloatArray>()

    init {
        root.viewTreeObserver.addOnGlobalLayoutListener { update() }
    }

    fun add(container: ViewGroup, radius: Float) {
        containers[container] = radius
        container.addOnLayoutChangeListener { _, _, _, _, _, _, _, _, _ -> update() }
        container.post { update() }
    }

    private fun shapes(drawable: Drawable?): List<GradientDrawable> = when (drawable) {
        is GradientDrawable -> listOf(drawable)
        is InsetDrawable -> shapes(drawable.drawable)
        is LayerDrawable -> (0 until drawable.numberOfLayers).flatMap { shapes(drawable.getDrawable(it)) }
        null -> emptyList()
        else -> if (drawable.current !== drawable) shapes(drawable.current) else emptyList()
    }

    private fun descendants(parent: ViewGroup): List<View> = (0 until parent.childCount).flatMap { index ->
        val child = parent.getChildAt(index)
        listOf(child) + if (child is ViewGroup && child !in containers) descendants(child) else emptyList()
    }

    private fun update() {
        for ((parent, radius) in containers.toMap()) {
            if (!parent.isShown || parent.width == 0 || parent.height == 0) continue
            val parentOrigin = IntArray(2).also(parent::getLocationOnScreen)
            val outer = min(radius, min(parent.width, parent.height) / 2f)
            for (child in descendants(parent)) {
                if (!child.isShown) continue
                val childOrigin = IntArray(2).also(child::getLocationOnScreen)
                for (shape in shapes(child.background?.mutate())) {
                    if (shape.shape != GradientDrawable.RECTANGLE || shape.bounds.isEmpty) continue
                    val bounds = shape.bounds
                    val shortSide = min(bounds.width(), bounds.height()).toFloat()
                    val base = original.getOrPut(shape) { shape.cornerRadii?.clone() ?: FloatArray(8) { shape.cornerRadius } }
                    // Pills and ellipses remain independent.
                    if (base.all { it >= shortSide / 2f }) continue
                    val top = childOrigin[1] + bounds.top - parentOrigin[1]
                    val left = childOrigin[0] + bounds.left - parentOrigin[0]
                    val right = parentOrigin[0] + parent.width - childOrigin[0] - bounds.right
                    val bottom = parentOrigin[1] + parent.height - childOrigin[1] - bounds.bottom
                    val gaps = listOf(top to left, top to right, bottom to right, bottom to left)
                    val result = base.clone()
                    for ((index, pair) in gaps.withIndex()) {
                        val (vertical, horizontal) = pair
                        if (vertical < 0 || horizontal < 0 || abs(vertical - horizontal) > 1 ||
                            base[index * 2] != base[index * 2 + 1]) continue
                        val r = nestedRadius(outer, (vertical + horizontal) / 2f, base[index * 2], shortSide)
                        result[index * 2] = r
                        result[index * 2 + 1] = r
                    }
                    if (!(shape.cornerRadii ?: FloatArray(8) { shape.cornerRadius }).contentEquals(result)) {
                        shape.cornerRadii = result
                    }
                }
            }
        }
    }
}
