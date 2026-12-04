"""Regression tests for bounded PNG decoding and process-local proofs."""
import hashlib
import random
import struct
import unittest
import zlib
from unittest.mock import patch

from tools import visual_preview as vp
from tools.visual_preview_local import PNGStructureCache
from test_visual_preview import chunk, png


def split_png(w,h,raw,*,color=6,split=13,compressed=None):
    stream=zlib.compress(raw) if compressed is None else compressed
    return (bytes.fromhex("89504e470d0a1a0a")
            +chunk(b"IHDR",struct.pack(">IIBBBBB",w,h,8,color,0,0,0))
            +chunk(b"IDAT",b"")
            +b"".join(chunk(b"IDAT",stream[i:i+split]) for i in range(0,len(stream),split))
            +chunk(b"IDAT",b"")+chunk(b"IEND",b""))


class StreamingPNGTests(unittest.TestCase):
    def test_fragmented_input_output_and_filter_boundaries(self):
        rng=random.Random(591)
        for color in (2,6):
            w,h=19,31
            stride=w*(3 if color==2 else 4)+1
            raw=bytearray(rng.randbytes(stride*h))
            raw[::stride]=bytes(i%5 for i in range(h))
            for limit in (1,17,64,127,512):
                with self.subTest(color=color,limit=limit), patch.object(vp,"_PNG_OUTPUT_BLOCK",limit), patch.object(vp,"_PNG_INPUT_BLOCK",11):
                    self.assertEqual(vp.png_dimensions(split_png(w,h,raw,color=color)),(w,h))
                    for row in (0,1,h-1):
                        bad=bytearray(raw)
                        bad[row*stride]=5
                        with self.assertRaises(vp.PreviewError):
                            vp.png_dimensions(split_png(w,h,bad,color=color))

    def test_exact_stream_length_and_termination(self):
        w,h=8,13
        raw=bytes((4*w+1)*h)
        compressed=zlib.compress(raw)
        for stream in (compressed[:-1],compressed+b"x",compressed+compressed,
                       zlib.compress(raw+b"x"),zlib.compress(raw[:-1]),b"not zlib"):
            with self.subTest(stream=stream[:15]), patch.object(vp,"_PNG_OUTPUT_BLOCK",31):
                with self.assertRaises(vp.PreviewError):
                    vp.png_dimensions(split_png(w,h,raw,compressed=stream,split=1))
        self.assertEqual(vp.png_dimensions(split_png(w,h,raw,split=1)),(w,h))

    def test_max_decoded_and_metadata_limits(self):
        w,h=4096,2047
        raw=bytes((w*4+1)*h)
        self.assertEqual(vp.png_dimensions(split_png(w,h,raw,split=65536)),(w,h))
        with self.assertRaises(vp.PreviewError):
            vp.png_dimensions(split_png(w,h+1,b"x"))
        for bad in (png(extra=chunk(b"tEXt",b"private")),png()+b"x"):
            with self.assertRaises(vp.PreviewError):
                vp.png_dimensions(bad)

    def test_positive_proofs_are_bounded_and_dimension_specific(self):
        c=PNGStructureCache()
        a=png()
        digest=hashlib.sha256(a).hexdigest()
        with patch.object(vp,"png_dimensions",wraps=vp.png_dimensions) as validate:
            c.check(a,digest,2,2)
            c.check(a,digest,2,2)
            self.assertEqual(validate.call_count,1)
            for _ in range(2):
                with self.assertRaises(vp.PreviewError):c.check(a,digest,3,2)
            self.assertEqual(validate.call_count,3)
            PNGStructureCache().check(a,digest,2,2)
            self.assertEqual(validate.call_count,4)
        with patch.object(PNGStructureCache,"LIMIT",2):
            for i in (1,2,3):
                data=png(raw=(bytes([0])+bytes([i])*6)*2)
                c.check(data,hashlib.sha256(data).hexdigest(),2,2)
            self.assertEqual(len(c._proofs),2)
            self.assertNotIn((digest,len(a),2,2),c._proofs)

if __name__=="__main__":
    unittest.main()
