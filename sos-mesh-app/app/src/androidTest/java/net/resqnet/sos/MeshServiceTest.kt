package net.resqnet.sos

import android.Manifest
import android.content.Context
import android.os.Build
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.rule.GrantPermissionRule
import net.resqnet.sos.ble.BlePermissions
import net.resqnet.sos.service.MeshService
import org.junit.After
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

/** The relay service enters the foreground and stops cleanly (works on emulators without Bluetooth too). */
@RunWith(AndroidJUnit4::class)
class MeshServiceTest {
    @get:Rule
    val permissions: GrantPermissionRule = GrantPermissionRule.grant(
        *buildList {
            addAll(BlePermissions.required())
            add(Manifest.permission.ACCESS_FINE_LOCATION)
            add(Manifest.permission.ACCESS_COARSE_LOCATION)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) add(Manifest.permission.POST_NOTIFICATIONS)
        }.distinct().toTypedArray(),
    )

    private val ctx: Context = ApplicationProvider.getApplicationContext()

    private fun waitFor(timeoutMs: Long = 10_000, condition: () -> Boolean): Boolean {
        val end = System.currentTimeMillis() + timeoutMs
        while (System.currentTimeMillis() < end) {
            if (condition()) return true
            Thread.sleep(100)
        }
        return condition()
    }

    @After fun tearDown() {
        MeshService.stop(ctx)
    }

    @Test fun startsInForegroundAndStops() {
        assertTrue(BlePermissions.hasRequired(ctx))
        assertTrue("start() refused", MeshService.start(ctx))
        assertTrue("service did not start", waitFor { MeshService.running })
        assertTrue("status not published", waitFor { ctx.graph.status.value.serviceRunning })
        MeshService.stop(ctx)
        assertTrue("service did not stop", waitFor { !MeshService.running })
        assertFalse(ctx.graph.status.value.serviceRunning)
    }

    @Test fun secondStartIsHarmless() {
        // start() is idempotent: a second call while running must not create a second instance or throw.
        assertTrue(MeshService.start(ctx))
        assertTrue(waitFor { MeshService.running })
        assertTrue(MeshService.start(ctx))
        assertTrue(MeshService.running)
    }
}
