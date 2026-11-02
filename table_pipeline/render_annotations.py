"""Prepara anotações degeneradas sem remover o conteúdo visual do desenho."""

import logging

_log = logging.getLogger("table_pipeline")


def expand_zero_dogleg_mleaders(doc) -> int:
    """Expande só MLEADERs de comprimento zero, na cópia em memória do render.

    O ezdxf divide por zero ao transformar esse caso dentro de INSERT. Suas
    próprias primitivas gráficas preservam texto e linhas sem essa transformação
    de MLEADER. O DWG/DXF de origem não é salvo nem modificado.
    """
    expanded = 0
    # A geração das setas pode registrar blocos auxiliares no próprio documento.
    for block in list(doc.blocks):
        for entity in list(block.query("MLEADER MULTILEADER")):
            if not any(leader.dogleg_length == 0 for leader in entity.context.leaders):
                continue
            # Produzir tudo antes de retirar a entidade original evita converter
            # uma falha de expansão em imagem aparentemente válida sem anotação.
            primitives = list(entity.virtual_entities())
            if not primitives:
                raise ValueError(
                    f"Anotação {entity.dxf.handle} não produziu primitivas gráficas."
                )
            handle = entity.dxf.handle
            for primitive in primitives:
                block.add_entity(primitive)
            block.delete_entity(entity)
            _log.info("Render: anotação %s expandida em %d primitivas, conteúdo preservado.",
                      handle, len(primitives))
            expanded += 1
    return expanded
