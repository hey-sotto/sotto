// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import SottoDesign
import SwiftUI

/// The third-party notices for Mac transcription, one disclosure per component.
struct LicensesSection: View {
    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            ForEach(LicenseNotices.all) { notice in
                DisclosureGroup {
                    VStack(alignment: .leading, spacing: 6) {
                        Text(notice.text)
                            .font(SottoFont.body(size: 11))
                            .foregroundStyle(SottoColor.slate)
                            .textSelection(.enabled)
                            .fixedSize(horizontal: false, vertical: true)
                        Link("Open the project page", destination: notice.link)
                            .font(SottoFont.body(size: 11))
                            .foregroundStyle(SottoColor.amber)
                    }
                    .padding(.top, 4)
                } label: {
                    HStack {
                        Text(notice.name)
                            .font(SottoFont.body(size: 12, weight: .semibold))
                            .foregroundStyle(SottoColor.mint)
                        Spacer(minLength: 0)
                        Text(notice.license)
                            .font(SottoFont.body(size: 11))
                            .foregroundStyle(SottoColor.slateDim)
                    }
                }
            }
        }
    }
}
