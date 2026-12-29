package net.resqnet.sos.service

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import net.resqnet.sos.graph

/** Restarts the relay after a reboot or app update if the user left it on (field trials survive reboots). */
class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        when (intent.action) {
            Intent.ACTION_BOOT_COMPLETED, Intent.ACTION_MY_PACKAGE_REPLACED -> {
                if (context.graph.settings.current.relayEnabled) MeshService.start(context)
            }
        }
    }
}
