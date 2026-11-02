// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice.bias

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * [Phonetics] has to reproduce the `jellyfish` Metaphone the #450 thresholds were measured with,
 * or every distance (and so every rewrite decision) silently moves. The expected codes below
 * were produced by `jellyfish.metaphone` 1.x over the investigation's name book plus words that
 * exercise each rule.
 */
class PhoneticsTest {
    private val jellyfishCodes =
        listOf(
            "MOM" to "MM",
            "DAD" to "TT",
            "JANE" to "JN",
            "DOE" to "T",
            "JOHN" to "JN",
            "SMITH" to "SM0",
            "MILLER" to "MLR",
            "JON" to "JN",
            "BAKER" to "BKR",
            "SARAH" to "SR",
            "LEE" to "L",
            "SARA" to "SR",
            "LOPEZ" to "LPS",
            "MO" to "M",
            "KHAN" to "KHN",
            "JOSE" to "JS",
            "GARCIA" to "KRX",
            "MOHAMMED" to "MHMT",
            "ALI" to "AL",
            "ZOE" to "S",
            "MARTIN" to "MRTN",
            "GRANDMA" to "KRNTM",
            "RENEE" to "RN",
            "DUBOIS" to "TBS",
            "CHLOE" to "XL",
            "NGUYEN" to "NKYN",
            "MICHELLE" to "MXL",
            "BAILEY" to "BL",
            "LUIS" to "LS",
            "REYES" to "RYS",
            "ROGERS" to "RJRS",
            "VICTORIA" to "FKTR",
            "HARRIS" to "HRS",
            "DENNIS" to "TNS",
            "DOROTHY" to "TR0",
            "WATSON" to "WTSN",
            "EVELYN" to "EFLN",
            "WHITE" to "WT",
            "RONALD" to "RNLT",
            "EDWARDS" to "ETWRTS",
            "BILLY" to "BL",
            "JACKSON" to "JKSN",
            "TIMOTHY" to "TM0",
            "MORGAN" to "MRKN",
            "ISABELLA" to "ISBL",
            "BROOKS" to "BRKS",
            "DANIEL" to "TNL",
            "KIM" to "KM",
            "ELIZABETH" to "ELSB0",
            "GLORIA" to "KLR",
            "PATEL" to "PTL",
            "WOOD" to "WT",
            "SAMUEL" to "SML",
            "RICHARDSON" to "RXRTSN",
            "WILLIAM" to "WLM",
            "ORTIZ" to "ORTS",
            "PAUL" to "PL",
            "DAVIS" to "TFS",
            "CHRISTOPHER" to "XRSTFR",
            "WALTER" to "WLTR",
            "THOMAS" to "0MS",
            "ALBERT" to "ALBRT",
            "CRUZ" to "KRS",
            "RUTH" to "R0",
            "SANCHEZ" to "SNXS",
            "ANNA" to "AN",
            "ROBINSON" to "RBNSN",
            "JACQUELINE" to "JKKLN",
            "TEXTMAN" to "TKSTMN",
            "TEXTMOM" to "TKSTMM",
            "TEXTMEGAN" to "TKSTMKN",
            "TEXTBOOK" to "TKSTBK",
            "MAAM" to "MM",
            "MUM" to "MM",
            "MAN" to "MN",
            "NO" to "N",
            "NOAH" to "N",
            "KNIGHT" to "NT",
            "GNOME" to "NM",
            "WRIGHT" to "RT",
            "PNEUMA" to "NM",
            "AERON" to "ERN",
            "SCHOOL" to "SXL",
            "CHRIS" to "XRS",
            "SCIENCE" to "SSNS",
            "PHILIP" to "FLP",
            "XAVIER" to "SFR",
            "XHOSA" to "XHS",
            "WHEELER" to "WLR",
            "BOMB" to "BM",
            "SIGN" to "S",
            "HIGH" to "H",
            "LAUGH" to "L",
            "DOUGH" to "T",
            "EDGE" to "EJ",
            "JUDGE" to "JJ",
            "NATION" to "NXN",
            "SESSION" to "SXN",
            "CHARLOTTE" to "XRLT",
            "ACCIDENT" to "AKSTNT",
            "YOLANDA" to "YLNT",
            "ZACK" to "SK",
            "QUINN" to "KN",
            "VICTOR" to "FKTR",
            "WHITNEY" to "WTN",
            "STEPHEN" to "STFN",
            "CIARA" to "XR",
            "SIOBHAN" to "XBHN",
            "BACCHUS" to "BKXS",
            "WATCH" to "WX",
        )

    @Test
    fun metaphoneMatchesJellyfishWordForWord() {
        for ((word, code) in jellyfishCodes) {
            assertEquals("metaphone($word)", code, Phonetics.metaphone(word))
        }
    }

    @Test
    fun distancesMatchTheInvestigation() {
        assertEquals(0.583, Phonetics.distance("MAN", "MOM"), 0.001)
        assertEquals(0.167, Phonetics.distance("MUM", "MOM"), 0.001)
        assertEquals(0.25, Phonetics.distance("MAAM", "MOM"), 0.001)
        assertEquals(0.226, Phonetics.distance("TEXTMAN", "TEXTMOM"), 0.001)
        assertEquals(0.183, Phonetics.distance("TEXTMAN", "TEXTMEGAN"), 0.001)
        assertEquals(0.0, Phonetics.distance("JOHN", "JOHN"), 0.0)
    }

    @Test
    fun levenshteinCountsEdits() {
        assertEquals(0, Phonetics.levenshtein("", ""))
        assertEquals(3, Phonetics.levenshtein("", "MOM"))
        assertEquals(1, Phonetics.levenshtein("JOHN", "JON"))
        assertEquals(2, Phonetics.levenshtein("MAN", "MOM"))
    }

    @Test
    fun homophonesAreOneSoundOneLetterApart() {
        assertTrue(Phonetics.homophone("JOHN", "JON"))
        assertTrue(Phonetics.homophone("sarah", "SARA"))
        assertFalse("a name is not its own homophone", Phonetics.homophone("JOHN", "JOHN"))
        assertFalse(Phonetics.homophone("JANE", "JOHN"))
        assertFalse(Phonetics.homophone("MO", "MOM"))
    }
}
