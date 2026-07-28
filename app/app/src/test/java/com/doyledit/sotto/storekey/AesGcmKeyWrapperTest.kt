// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.storekey

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Test
import javax.crypto.AEADBadTagException
import javax.crypto.KeyGenerator

class AesGcmKeyWrapperTest {
    private fun randomKek() = KeyGenerator.getInstance("AES").apply { init(256) }.generateKey()

    @Test
    fun wrapThenUnwrapRoundTripsThePlaintext() {
        val wrapper = AesGcmKeyWrapper(randomKek())
        val secret = ByteArray(32) { it.toByte() }

        val unwrapped = wrapper.unwrap(wrapper.wrap(secret))

        assertArrayEquals(secret, unwrapped)
    }

    @Test
    fun wrapPrependsAFreshNonceSoTwoWrapsDiffer() {
        val wrapper = AesGcmKeyWrapper(randomKek())
        val secret = ByteArray(32) { 7 }

        val a = wrapper.wrap(secret)
        val b = wrapper.wrap(secret)

        assertFalse("nonce must be random per wrap", a.contentEquals(b))
    }

    @Test
    fun unwrapWithAWrongKeyFailsLoud() {
        val secret = ByteArray(32) { 3 }
        val blob = AesGcmKeyWrapper(randomKek()).wrap(secret)

        assertThrows(AEADBadTagException::class.java) {
            AesGcmKeyWrapper(randomKek()).unwrap(blob)
        }
    }

    @Test
    fun unwrapRejectsATooShortBlob() {
        val wrapper = AesGcmKeyWrapper(randomKek())
        assertThrows(IllegalArgumentException::class.java) {
            wrapper.unwrap(ByteArray(4))
        }
    }
}
