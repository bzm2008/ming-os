import importlib.util
from pathlib import Path
import unittest
from PIL import Image, ImageDraw

spec = importlib.util.spec_from_file_location('windowvm2701_contract', Path(__file__).resolve().parents[1] / 'tools/qa/windowvm2701/contract.py')
contract = importlib.util.module_from_spec(spec)
spec.loader.exec_module(contract)


class WindowVMContract(unittest.TestCase):
    def test_only_precisely_pinned_media(self):
        self.assertEqual(contract.pin('overlay\n'), {'baseline': contract.BASE, 'overlay': contract.BASE})
        self.assertEqual(contract.pin('overlay 02\n'),contract.pin('overlay\n'))
        candidate = ('12345678', 'a'*40, 'b'*64, 1700000000)
        self.assertEqual(contract.pin('native ' + ' '.join(map(str, candidate)) + '\n')['native'], candidate)
        for request in ('overlay', 'overlay\nextra\n', 'native 1 ' + 'a'*40 + ' ' + 'b'*64 + ' 9\n'):
            with self.assertRaises(RuntimeError):
                contract.pin(request)

    def test_unique_icon_and_body_pixel_witness(self):
        image = Image.new('RGB', (100, 100), '#174952')
        self.assertEqual(contract.occupancy(image, contract.ICON)['pixels'], 0)
        ImageDraw.Draw(image).rectangle((22, 42, 39, 59), fill=contract.ICON)
        self.assertEqual(contract.occupancy(image, contract.ICON), {'pixels': 324, 'bbox': (22, 42, 40, 60)})
        self.assertEqual(contract.occupancy(image, contract.BODY)['pixels'], 0)
        original = Image.new('RGB', (100, 100), '#174952')
        self.assertEqual(contract.changed_pixels(image, original), 324)
        self.assertEqual(contract.changed_pixels(image, image), 0)

    def test_p95_uses_observed_samples_and_missing_rows_fail(self):
        self.assertEqual(contract.quantiles(list(range(1, 21))), {'p50': 10.5, 'p95': 19, 'max': 20})
        with self.assertRaises(RuntimeError):
            contract.summarize([])


if __name__ == '__main__':
    unittest.main()
