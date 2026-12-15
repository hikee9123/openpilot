"""Adreno 630 convolution for the fixed dashboard detector graphs only."""
from dataclasses import replace

from tinygrad import Tensor, UOp
from tinygrad.nn.onnx import onnx_ops
from tinygrad.uop.ops import KernelInfo, Ops


def conv(x, w, b=None, **opts):
  batch, inputs, height, width = x.shape
  outputs, _, kh, kw = w.shape
  stride = opts.get("strides", (1, 1))[0]
  # The texture pitch must be a multiple of 64 bytes. Leave grouped, depthwise,
  # first RGB and unaligned output layers with the standard ONNX implementation.
  if (batch != 1 or opts.get("group", 1) != 1 or inputs % 4 or outputs % 8 or (width * inputs) % 32
      or kh != kw or kh not in (1, 3) or stride not in (1, 2) or height % stride or width % stride
      or opts.get("strides") != (stride, stride) or opts.get("pads") != (kh // 2,) * 4
      or opts.get("dilations") != (1, 1) or opts.get("auto_pad", "NOTSET") != "NOTSET"):
    return onnx_ops["Conv"](x, w, b, **opts)

  oh, ow = height // stride, width // stride
  ci, co = inputs // 4, outputs // 4
  tiles = (ow + 3) // 4
  count = tiles * oh * co

  def kernel(out, image, weights):
    def texture(t, shape):
      return t.base.replace(arg=replace(t.base.arg, image=shape))

    name = f"detector_{inputs}_{outputs}_{kh}_{height}_{width}_{stride}"
    sink = UOp.sink(out.base, texture(image, (height, width * ci)), texture(weights, (kh * kw * ci, outputs)),
                    UOp.special((count + 63) // 64, "gidx0"), UOp.special(64, "lidx0"), arg=KernelInfo(name=name))
    # Each thread shares a 4x4 block of weights across four adjacent pixels.
    # The sampler supplies zero padding. Buffer stores avoid Adreno image-write lowering failures.
    source = f"""__kernel void {name}(__global float4 *out, read_only image2d_t a, read_only image2d_t w) {{
      const sampler_t smp = CLK_NORMALIZED_COORDS_FALSE | CLK_ADDRESS_CLAMP | CLK_FILTER_NEAREST;
      int id = get_group_id(0)*64 + get_local_id(0);
      if (id >= {count}) return;
      int c = id % {co}, x = (id/{co}) % {tiles} * 4, y = id/{co * tiles};
      float4 r0=0, r1=0, r2=0, r3=0;
      for (int ky=0; ky<{kh}; ky++) for (int kx=0; kx<{kw}; kx++) for (int i=0; i<{ci}; i++) {{
        int j = (ky*{kw}+kx)*{ci}+i;
        float4 p = read_imagef(w,smp,(int2)(4*c,j)), q = read_imagef(w,smp,(int2)(4*c+1,j));
        float4 r = read_imagef(w,smp,(int2)(4*c+2,j)), t = read_imagef(w,smp,(int2)(4*c+3,j));
        int u = (x*{stride}+kx-{kw // 2})*{ci}+i, v = y*{stride}+ky-{kh // 2};
        #define DOT(acc,dx) {{ float4 l=read_imagef(a,smp,(int2)(u+dx*{ci * stride},v)); acc+=l.x*p+l.y*q+l.z*r+l.w*t; }}
        DOT(r0,0) DOT(r1,1) DOT(r2,2) DOT(r3,3)
      }}
      int o = (y*{ow}+x)*{co}+c;
      out[o] = r0;
      if (x+1<{ow}) out[o+{co}] = r1;
      if (x+2<{ow}) out[o+{2 * co}] = r2;
      if (x+3<{ow}) out[o+{3 * co}] = r3;
    }}"""
    return UOp(Ops.PROGRAM, src=(sink, UOp(Ops.LINEAR, src=tuple(sink.toposort())), UOp(Ops.SOURCE, arg=source)))

  # Store inputs and weights as FP16 textures but accumulate and return FP32.
  image = x.permute(0, 2, 3, 1).half().contiguous()
  weights = w.reshape(co, 4, ci, 4, kh, kw).permute(4, 5, 2, 0, 3, 1).half().contiguous()
  result = Tensor.empty(1, oh, ow, outputs).custom_kernel(image, weights, fxn=kernel)[0].permute(0, 3, 1, 2)
  return result if b is None else result + b.reshape(1, -1, 1, 1)
