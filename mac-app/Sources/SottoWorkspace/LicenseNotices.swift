// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import Foundation

/// One third-party component the Mac transcription feature ships or downloads, with the
/// notice its license asks us to show.
public struct LicenseNotice: Sendable, Equatable, Identifiable {
    /// What the component is.
    public let name: String
    /// The SPDX identifier of the license.
    public let license: String
    /// The attribution or license notice, taken from the package's own license file.
    public let text: String
    /// Where the component, or its corresponding source, can be found.
    public let link: URL

    public var id: String {
        name
    }
}

/// The notices the Licenses section of Settings lists.
public enum LicenseNotices {
    /// Every component, in the order the screen lists them.
    public static let all: [LicenseNotice] = [parakeet, sherpaOnnx, libopus]

    private static let parakeet = LicenseNotice(
        name: "NVIDIA Parakeet TDT 0.6B v2",
        license: "CC-BY-4.0",
        text: """
        NVIDIA Parakeet TDT 0.6B v2, by NVIDIA, is licensed under the Creative Commons \
        Attribution 4.0 International license (https://creativecommons.org/licenses/by/4.0/). \
        sotto downloads an int8 export of the model, published by the sherpa-onnx project, when \
        you turn on Mac transcription. The model is not changed by sotto. Source and model card: \
        https://huggingface.co/nvidia/parakeet-tdt-0.6b-v2
        """,
        link: URL(string: "https://huggingface.co/nvidia/parakeet-tdt-0.6b-v2")!
    )

    private static let sherpaOnnx = LicenseNotice(
        name: "sherpa-onnx",
        license: "Apache-2.0",
        text: """
        sherpa-onnx, by the sherpa-onnx development team, runs the speech model. It is licensed \
        under the Apache License, Version 2.0. You may obtain a copy of the license at \
        https://www.apache.org/licenses/LICENSE-2.0. The software is distributed on an "AS IS" \
        basis, without warranties or conditions of any kind.
        """,
        link: URL(string: "https://github.com/k2-fsa/sherpa-onnx")!
    )

    private static let libopus = LicenseNotice(
        name: "libopus",
        license: "BSD-3-Clause",
        text: """
        The copyright holders, 2001-2023, are Xiph.Org, Skype Limited, Broadcom, Octasic, Jean-Marc Valin, Timothy B. \
        Terriberry, CSIRO, Gregory Maxwell, Mark Borgerding, Erik de Castro Lopo, Mozilla, Amazon. \
        Redistribution and use in source and binary forms, with or without modification, are \
        permitted provided that the copyright notice, this list of conditions and the disclaimer \
        are retained, and the names of Internet Society, IETF or IETF Trust and of specific \
        contributors are not used to endorse or promote products derived from the software without \
        permission. THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" \
        AND ANY EXPRESS OR IMPLIED WARRANTIES ARE DISCLAIMED. Full text: \
        https://github.com/xiph/opus/blob/main/COPYING
        """,
        link: URL(string: "https://opus-codec.org")!
    )
}
