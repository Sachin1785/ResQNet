package net.resqnet.sos.fieldlog

import android.content.ClipData
import android.content.Context
import android.content.Intent
import android.net.Uri
import androidx.core.content.FileProvider
import java.io.File

/** Shares the field-trial CSV files through the system share sheet (FileProvider, read-only grants). */
object LogExporter {
    fun shareIntent(ctx: Context, files: List<File>): Intent? {
        if (files.isEmpty()) return null
        val authority = "${ctx.packageName}.fileprovider"
        val uris: List<Uri> = files.map { FileProvider.getUriForFile(ctx, authority, it) }
        val send = if (uris.size == 1) {
            Intent(Intent.ACTION_SEND).putExtra(Intent.EXTRA_STREAM, uris[0])
        } else {
            Intent(Intent.ACTION_SEND_MULTIPLE).putParcelableArrayListExtra(Intent.EXTRA_STREAM, ArrayList(uris))
        }
        send.type = "text/csv"
        send.putExtra(Intent.EXTRA_SUBJECT, "ResQNet SOS mesh field logs (${files.size} file(s))")
        send.clipData = ClipData.newUri(ctx.contentResolver, files[0].name, uris[0]).also { clip ->
            uris.drop(1).forEach { clip.addItem(ClipData.Item(it)) }
        }
        send.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        return Intent.createChooser(send, "Export field logs").addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
    }
}
