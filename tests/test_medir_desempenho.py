import contextlib
import io
import json
import os
import tempfile
import types
import unittest
from unittest.mock import patch

from scripts import medir_desempenho


class MedirDesempenhoTests(unittest.TestCase):
    def setUp(self):
        self.chamadas = []

    def post_falso(self, url, files, data, timeout):
        self.chamadas.append(data["workers"])
        corpo = {"tempo_ms": 1000 * len(self.chamadas), "quantidade": 4,
                 "distribuicao": [{"tentativas": 1}, {"tentativas": 2}, {"tentativas": 1}, {"tentativas": 1}]}
        return types.SimpleNamespace(status_code=200, json=lambda: corpo)

    def medir(self, lista_workers, vivos=2, status="ok"):
        saude = {"status": status, "workers": {f"http://worker{i}:8001": "vivo" for i in range(vivos)}}
        with patch("scripts.medir_desempenho.requests.post", side_effect=self.post_falso), \
                patch("scripts.medir_desempenho.requests.get", return_value=types.SimpleNamespace(json=lambda: saude)), \
                contextlib.redirect_stderr(io.StringIO()):
            return medir_desempenho.medir_distribuido("http://api", lista_workers, 2)

    def test_ganho_previsto_segue_o_worker_com_mais_blocos(self):
        self.assertAlmostEqual(medir_desempenho.ganho_previsto(1), 1 / (4 * 0.36), places=2)
        self.assertAlmostEqual(medir_desempenho.ganho_previsto(2), 1 / (2 * 0.36), places=2)
        self.assertAlmostEqual(medir_desempenho.ganho_previsto(3), 1 / (2 * 0.36), places=2)
        self.assertAlmostEqual(medir_desempenho.ganho_previsto(4), 1 / 0.36, places=2)

    def test_distribuido_descarta_o_aquecimento_e_soma_os_reenvios(self):
        medicoes = self.medir([2])

        self.assertEqual(len(medicoes), len(medir_desempenho.CASOS))
        self.assertEqual(self.chamadas, [2] * 3 * len(medir_desempenho.CASOS))
        self.assertEqual(medicoes[0]["workers"], 2)
        self.assertEqual(medicoes[0]["tempos_ms"], [2000, 3000])
        self.assertEqual(medicoes[0]["contagens"], [4, 4])
        self.assertEqual(medicoes[0]["reenvios"], 2)

    def test_distribuido_nao_mede_sem_workers_suficientes(self):
        with self.assertRaises(SystemExit):
            self.medir([4], vivos=2)
        with self.assertRaises(SystemExit):
            self.medir([2], status="degradado")
        self.assertEqual(self.chamadas, [])

    def test_tabela_calcula_o_ganho_sobre_a_execucao_em_uma_maquina(self):
        local = [{"workers": 0, "imagem": "foto.jpg", "objeto": "lata", "tempos_ms": [20000, 20000],
                  "contagens": [3, 3], "reenvios": 0}]
        distribuido = [{"workers": 2, "imagem": "foto.jpg", "objeto": "lata", "tempos_ms": [9000, 11000],
                        "contagens": [3, 4], "reenvios": 1}]
        saida = io.StringIO()
        with tempfile.TemporaryDirectory() as pasta:
            caminhos = []
            for nome, dados in (("local.json", local), ("distribuido.json", distribuido)):
                caminhos.append(os.path.join(pasta, nome))
                with open(caminhos[-1], "w", encoding="utf-8") as arquivo:
                    json.dump(dados, arquivo)
            with contextlib.redirect_stdout(saida):
                medir_desempenho.mostrar_tabela(caminhos)

        linhas = saida.getvalue().splitlines()
        self.assertEqual(linhas[1].split(), ["foto.jpg", "1", "máquina", "20.0s", "0.0s", "-", "-", "3", "0"])
        self.assertEqual(linhas[2].split(), ["foto.jpg", "2", "worker(s)", "10.0s", "1.4s", "2.00", "1.39", "3/4", "1"])
        self.assertEqual(linhas[3], "ganho médio com 2 worker(s): 2.00 (previsto 1.39)")


if __name__ == "__main__":
    unittest.main()
