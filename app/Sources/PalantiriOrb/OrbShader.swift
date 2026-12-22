// The Palantiri orb: a frosted glass sphere with a slow field of light
// drawn inside it. Compiled at run time, so building needs no Xcode.

enum OrbShader {
    static let source = """
    #include <metal_stdlib>
    using namespace metal;

    struct VOut {
        float4 position [[position]];
        float2 uv;
    };

    struct OrbParams {
        float time;
        float level;     // 0...1, voice loudness while listening
        float activity;  // 0 idle, 1 thinking, 2 acting
        float glow;      // outer halo strength, 0 for app icons
        float radius;    // sphere radius in normalized units (<= 1)
        float hue;       // small tint shift, -1...1
        float2 pad;
    };

    vertex VOut orb_vertex(uint vid [[vertex_id]]) {
        float2 corners[3] = { float2(-1.0, -1.0), float2(3.0, -1.0), float2(-1.0, 3.0) };
        VOut out;
        out.position = float4(corners[vid], 0.0, 1.0);
        out.uv = corners[vid];
        return out;
    }

    static float hash21(float2 p) {
        p = fract(p * float2(233.34, 851.73));
        p += dot(p, p + 23.45);
        return fract(p.x * p.y);
    }

    static float valueNoise(float2 p) {
        float2 i = floor(p);
        float2 f = fract(p);
        float2 u = f * f * (3.0 - 2.0 * f);
        float a = hash21(i);
        float b = hash21(i + float2(1.0, 0.0));
        float c = hash21(i + float2(0.0, 1.0));
        float d = hash21(i + float2(1.0, 1.0));
        return mix(mix(a, b, u.x), mix(c, d, u.x), u.y);
    }

    static float fbm(float2 p) {
        float total = 0.0;
        float amp = 0.5;
        for (int i = 0; i < 4; i++) {
            total += amp * valueNoise(p);
            p = p * 2.03 + float2(17.1, 9.3);
            amp *= 0.5;
        }
        return total;
    }

    static float blob(float2 p, float2 c, float r) {
        float2 d = (p - c) / r;
        return exp(-dot(d, d));
    }

    static float2 rotate(float2 p, float a) {
        float s = sin(a), c = cos(a);
        return float2(c * p.x - s * p.y, s * p.x + c * p.y);
    }

    // Distance in pixels to the nearest contour of v, and its glow.
    static float contour(float v, float widthPx, thread float &glow) {
        float w = max(fwidth(v), 1e-4);
        float d = abs(fract(v - 0.5) - 0.5) / w;
        glow = exp(-d * 0.22);
        return 1.0 - smoothstep(widthPx * 0.5, widthPx * 0.5 + 1.0, d);
    }

    fragment float4 orb_fragment(VOut in [[stage_in]], constant OrbParams &P [[buffer(0)]]) {
        float2 uv = in.uv;
        float R = P.radius;
        float2 p = uv / R;
        float r = length(p);
        float px = fwidth(r);

        // Soft halo around the sphere (none on icons).
        float halo = P.glow * exp(-max(r - 1.0, 0.0) * 9.0) * smoothstep(1.0 - px, 1.0 + px, r);
        float3 haloColor = float3(0.62, 0.72, 1.0) * (0.55 + 0.45 * P.level);

        float inside = 1.0 - smoothstep(1.0 - px * 1.2, 1.0 + px * 1.2, r);
        if (inside <= 0.0) {
            return float4(haloColor * halo * 0.5, halo * 0.5);
        }

        float t = P.time;
        float z = sqrt(max(0.0, 1.0 - r * r));
        float speed = 0.06 + 0.10 * P.activity + 0.25 * P.level;

        // Glass bends the field a little toward the rim.
        float2 q = p * (1.0 + 0.22 * r * r);

        // The eye: where the field lines gather.
        float2 eye = float2(-0.06 + 0.035 * sin(t * 0.31), 0.0 + 0.03 * cos(t * 0.23));
        float2 warp = float2(valueNoise(q * 0.9 + float2(t * speed, 0.0)), valueNoise(q * 0.9 + float2(5.2, -t * speed))) - 0.5;
        float2 qw = q + warp * (0.07 + 0.16 * P.level);
        float2 d = rotate(qw - eye, t * (0.02 + 0.12 * P.activity));
        float dist = length(d);

        // A source in a uniform flow: rings near the eye that open into
        // sweeping lines on the far side.
        float field = 0.50 * log(dist + 0.012) + 0.95 * d.x - 0.10 * d.y + 0.12 * d.y * d.y;
        float density = 3.5;

        float glowA;
        float lineA = contour(field * density, 1.9, glowA);

        // Lines brighten and fade along their length.
        float strength = smoothstep(0.25, 0.75, fbm(q * 1.1 + float2(-t * 0.05, t * 0.04)));
        strength = mix(0.25, 1.0, strength);
        strength *= smoothstep(0.035, 0.09, dist);

        // Pearl base with pastel washes.
        float3 lavender = float3(0.70, 0.70, 0.80);
        float3 peach    = float3(0.93, 0.76, 0.64);
        float3 sky      = float3(0.62, 0.78, 0.95);
        float3 lilac    = float3(0.76, 0.70, 0.88);
        float3 base = lavender;
        float2 drift = float2(sin(t * 0.17), cos(t * 0.13)) * 0.06;
        base = mix(base, peach, 0.85 * blob(p, float2(-0.30, -0.42) + drift, 0.62));
        base = mix(base, sky,   0.80 * blob(p, float2(0.70, 0.10) - drift, 0.62));
        base = mix(base, lilac, 0.55 * blob(p, float2(-0.10, 0.70) + drift.yx, 0.55));
        base = mix(base, float3(0.90, 0.89, 0.95), 0.45 * blob(p, eye, 0.40));
        base += (fbm(q * 2.2 + t * 0.03) - 0.5) * 0.06;

        // Hue nudge: warmer or cooler.
        base = mix(base, base * float3(1.04, 0.98, 0.92), max(P.hue, 0.0));
        base = mix(base, base * float3(0.92, 0.98, 1.06), max(-P.hue, 0.0));

        // Lines take the tint of the wash they cross.
        float3 lineColor = float3(1.0);
        lineColor = mix(lineColor, float3(0.78, 0.90, 1.0), 0.7 * blob(p, float2(0.70, 0.10), 0.6));
        lineColor = mix(lineColor, float3(1.0, 0.90, 0.80), 0.5 * blob(p, float2(-0.30, -0.42), 0.6));

        float lineGain = (0.80 + 0.6 * P.level) * strength;
        float3 color = base;
        color = mix(color, lineColor, clamp(lineA * lineGain, 0.0, 1.0));
        color += lineColor * glowA * 0.22 * lineGain;

        // The eye itself.
        float e = length(p - eye);
        float pulse = 0.5 + 0.5 * sin(t * (1.2 + 2.0 * P.activity));
        color += float3(1.0, 0.98, 0.95) * exp(-e * e * 6000.0) * (0.9 + 0.3 * P.level);
        color += float3(1.0, 0.92, 0.85) * exp(-e * e * 150.0) * (0.10 + 0.15 * pulse * P.activity + 0.3 * P.level);
        float ring = abs(e - 0.026);
        color += float3(0.95, 0.95, 1.0) * exp(-ring * ring * 60000.0) * 0.45;

        // Glass: soft inner shading, a bright rim and a highlight.
        float shade = mix(0.86, 1.0, smoothstep(0.0, 0.9, z));
        color *= shade;
        float fresnel = pow(1.0 - z, 3.0);
        color = mix(color, float3(0.90, 0.92, 0.98), fresnel * 0.45);
        float rimLine = exp(-pow((r - 0.975) / (px * 2.2 + 0.006), 2.0));
        color = mix(color, float3(1.0), rimLine * 0.75);
        float edgeDark = smoothstep(0.985, 1.0, r);
        color = mix(color, float3(0.55, 0.58, 0.68), edgeDark * 0.55);
        float2 hl = p - float2(-0.42, 0.52);
        color += float3(1.0) * exp(-dot(hl, hl) * 5.0) * 0.10;

        color = clamp(color, 0.0, 1.0);
        float alpha = inside * mix(0.90, 0.97, z);
        return float4(color * alpha + haloColor * halo * 0.5 * (1.0 - alpha), alpha + halo * 0.5 * (1.0 - alpha));
    }
    """
}
