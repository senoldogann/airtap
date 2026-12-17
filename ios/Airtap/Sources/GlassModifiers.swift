import SwiftUI

// MARK: - Authentic iOS 26 Liquid Glass Modifier (with sculpted rim & iOS 18 fallback)

struct IOSLiquidGlassModifier<S: InsettableShape>: ViewModifier {
    let shape: S
    let tint: Color

    func body(content: Content) -> some View {
        let rim = LinearGradient(
            colors: [
                Color.white.opacity(0.32),
                Color.white.opacity(0.07),
                Color.white.opacity(0.15),
            ],
            startPoint: .topLeading,
            endPoint: .bottomTrailing
        )
        if #available(iOS 26.0, *) {
            content
                .glassEffect(.regular.tint(tint).interactive(), in: shape)
                .overlay(shape.strokeBorder(rim, lineWidth: 0.75))
        } else {
            content
                .background(.ultraThinMaterial, in: shape)
                .background(tint, in: shape)
                .overlay(shape.strokeBorder(rim, lineWidth: 0.75))
        }
    }
}

extension View {
    func liquidGlass<S: InsettableShape>(in shape: S, tint: Color = Color.black.opacity(0.24)) -> some View {
        modifier(IOSLiquidGlassModifier(shape: shape, tint: tint))
    }
}

// MARK: - Risk-2 Slide-to-Confirm Liquid Glass Control

struct SlideToConfirmView: View {
    let title: String
    let onConfirm: () -> Void

    @State private var offsetX: CGFloat = 0
    @State private var confirmed = false

    var body: some View {
        GeometryReader { geo in
            let maxDrag = max(1, geo.size.width - 56)
            let progress = min(1, max(0, offsetX / maxDrag))

            ZStack(alignment: .leading) {
                Capsule()
                    .fill(Color.red.opacity(0.18 + progress * 0.48))
                    .overlay(Capsule().strokeBorder(Color.white.opacity(0.24), lineWidth: 0.8))

                Text(confirmed ? "Onaylandı" : title)
                    .font(.system(size: 14, weight: .semibold, design: .rounded))
                    .foregroundStyle(.white.opacity(confirmed ? 1 : max(0.35, 1 - progress * 1.1)))
                    .frame(maxWidth: .infinity)

                Circle()
                    .fill(.white)
                    .frame(width: 48, height: 48)
                    .overlay(
                        Image(systemName: confirmed ? "checkmark" : "chevron.right")
                            .font(.system(size: 16, weight: .bold))
                            .foregroundStyle(.black)
                    )
                    .shadow(color: .black.opacity(0.28), radius: 8, y: 3)
                    .padding(4)
                    .offset(x: offsetX)
                    .gesture(
                        DragGesture(minimumDistance: 0)
                            .onChanged { val in
                                guard !confirmed else { return }
                                offsetX = min(maxDrag, max(0, val.translation.width))
                            }
                            .onEnded { _ in
                                guard !confirmed else { return }
                                if offsetX >= maxDrag * 0.82 {
                                    confirmed = true
                                    withAnimation(.spring(response: 0.25, dampingFraction: 0.8)) {
                                        offsetX = maxDrag
                                    }
                                    onConfirm()
                                } else {
                                    withAnimation(.spring(response: 0.32, dampingFraction: 0.78)) {
                                        offsetX = 0
                                    }
                                }
                            }
                    )
            }
        }
        .frame(height: 56)
    }
}
