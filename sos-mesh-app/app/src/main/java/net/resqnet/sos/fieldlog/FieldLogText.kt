package net.resqnet.sos.fieldlog

/** Small helpers for the free-text `detail` column and file names of the field log. */
object FieldLogText {
    /** `key=value;key=value` (null values skipped; ';' inside values replaced). */
    fun detail(vararg pairs: Pair<String, Any?>): String =
        pairs.filter { it.second != null }.joinToString(";") { (k, v) -> "$k=${v.toString().replace(';', ',')}" }

    /** File-name-safe session label. */
    fun safeLabel(label: String): String =
        label.trim().replace(Regex("[^A-Za-z0-9._-]+"), "_").trim('_').take(40).ifEmpty { "trial" }
}
