import unittest
import pymupdf
from app.src.application.services.pre_proces.pre_tecnico_operacional import PreTecnicoOperacionalService, _campo_casilla, _es_formulario, campo_horario

class PreTecnicoTests(unittest.TestCase):
    def test_narrativo_multipagina(self):
        r = PreTecnicoOperacionalService()._extraer_narrativo(['II) Analisis Ubicacion y horario de abastecimiento:\nServicio de 8 a 12.', 'Sin interrupciones.\nIII) Conclusiones\nEXCLUIR'], 'test.pdf')
        self.assertEqual(r.paginas, [1, 2])
        self.assertIn('Sin interrupciones.', r.texto_extraido)
        self.assertNotIn('EXCLUIR', r.texto_extraido)

    def test_formulario(self):
        texto = 'INFORME TECNICO OPERACIONAL\nDATOS DEL PREDIO\nREPORTE DE INTERRUPCIONES\nREPORTE DE VALVULAS DE PURGA DE AIRE\nReporte de presion\nPROMEDIO: 41.103'
        self.assertTrue(_es_formulario(texto))
        self.assertFalse(_es_formulario('Otro documento'))
        with pymupdf.open() as doc:
            doc.new_page().insert_text((40,40), texto)
            doc.new_page().insert_text((40,40), 'Anexo')
            r = PreTecnicoOperacionalService()._extraer_formulario(doc, 'test.pdf')
        self.assertEqual(r.formato, 'formulario')
        self.assertEqual(r.paginas, [1])
        self.assertIn('41.103', r.texto_extraido)
        self.assertIn('No determinada', r.texto_extraido)
        self.assertNotIn('Anexo', r.texto_extraido)

    def test_casillas(self):
        for marcas, esperado in [([], 'No determinada'), ([350], 'Operativa'), ([490], 'Inoperativa'), ([350, 490], 'No determinada')]:
            with self.subTest(marcas=marcas), pymupdf.open() as doc:
                p = doc.new_page()
                p.insert_text((40,100), 'Estado de la VPA')
                p.insert_text((290,100), 'Operativa')
                p.insert_text((420,100), 'Inoperativa')
                p.draw_rect(pymupdf.Rect(345,85,365,105))
                p.draw_rect(pymupdf.Rect(485,85,505,105))
                for x in marcas:
                    p.insert_text((x,100), 'X')
                r = _campo_casilla(p, 'Estado de la VPA', ('Operativa','Inoperativa'))
                self.assertIs(r['valor'], {'Operativa': True, 'Inoperativa': False}.get(esperado), r)

    def test_marca_fuera_de_casilla_no_se_acepta(self):
        with pymupdf.open() as doc:
            p = doc.new_page()
            p.insert_text((40,100), 'Estado de la VPA')
            p.insert_text((290,100), 'Operativa')
            p.insert_text((420,100), 'Inoperativa')
            p.draw_rect(pymupdf.Rect(345,85,365,105))
            p.draw_rect(pymupdf.Rect(485,85,505,105))
            p.insert_text((370,100), 'X')
            self.assertIsNone(_campo_casilla(p, 'Estado de la VPA', ('Operativa','Inoperativa'))['valor'])

    def test_etiqueta_con_acentos_y_marca_minuscula(self):
        with pymupdf.open() as doc:
            p = doc.new_page()
            p.insert_text((40,100), 'Estádo de la VPA')
            p.insert_text((290,100), 'Operativa')
            p.insert_text((420,100), 'Inoperativa')
            p.draw_rect(pymupdf.Rect(345,85,365,105))
            p.draw_rect(pymupdf.Rect(485,85,505,105))
            p.insert_text((350,100), 'x')
            self.assertIs(_campo_casilla(p, 'Estado de la VPA', ('Operativa','Inoperativa'))['valor'], True)

    def test_horarios(self):
        casos = [
            ('0:00 A 23:00', False, 1),
            ('0:00 A 24:00', True, 1),
            ('3:30 A 7:40 - 19:20 A 20:20', False, 2),
            ('22:00 A 06:00', False, 1),
            ('00:00 A 12:00 - 12:00 A 24:00', True, 2),
            ('25:00 A 26:00', None, 0),
            ('03:70 A 05:00', None, 0),
            ('00:00 A 00:00', None, 0),
            ('03:30 A 07:40 texto ambiguo', None, 0),
        ]
        for horario, continuo, cantidad in casos:
            with self.subTest(horario=horario):
                r = campo_horario(f'HORA DE SUMINISTRO: {horario} FUENTE DE ABASTECIMIENTO: sector')
                self.assertIs(r['continuo'], continuo)
                self.assertEqual(len(r['intervalos']), cantidad)

    def test_formularios_multiples_no_se_mezclan(self):
        texto = 'INFORME TECNICO OPERACIONAL\nDATOS DEL PREDIO\nREPORTE DE INTERRUPCIONES\nREPORTE DE VALVULAS DE PURGA DE AIRE'
        with pymupdf.open() as doc:
            doc.new_page().insert_text((40,40), texto)
            doc.new_page().insert_text((40,40), texto)
            with self.assertRaisesRegex(ValueError, 'más de un formulario'):
                PreTecnicoOperacionalService()._extraer_formulario(doc, 'doble.pdf')
