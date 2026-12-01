"""Contrato da API: formato do evento de entrada e do resultado da classificação."""
from datetime import date, datetime
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Evento(BaseModel):
    """Cotação recebida do pipeline de streaming. Campos extras são aceitos e ignorados."""
    model_config = ConfigDict(extra="ignore")

    evento_id: str = Field(min_length=1, max_length=100)
    data: date
    ceasa: str = Field(min_length=2, max_length=2, description="UF da CEASA, ex.: GO")
    produto: str = Field(min_length=1, max_length=100, description="produto canônico, ex.: tomate")
    preco_comum: float = Field(gt=0, description="R$ por kg")

    @field_validator("ceasa")
    @classmethod
    def ceasa_maiuscula(cls, v: str) -> str:
        return v.strip().upper()

    @field_validator("produto")
    @classmethod
    def produto_minusculo(cls, v: str) -> str:
        return v.strip().lower()

    @property
    def unique_id(self) -> str:
        return f"{self.ceasa}__{self.produto}"


class Classe(str, Enum):
    ACIMA = "ACIMA_DO_ESPERADO"
    NORMAL = "NORMAL"
    ABAIXO = "ABAIXO_DO_ESPERADO"
    SEM_PREVISAO = "SEM_PREVISAO"


class Resultado(BaseModel):
    """O que a API anexa ao evento."""
    evento_id: str
    unique_id: str
    preco_comum: float
    preco_previsto: float | None = Field(description="yhat do campeão para a série no dia do evento")
    desvio_pct: float | None = Field(description="(preco_comum - preco_previsto) / preco_previsto * 100")
    score: float | None = Field(description="|desvio_pct| / limiar_pct; acima de 1 = fora do esperado")
    classe: Classe
    limiar_pct: float
    modelo: str | None
    versao_id: str | None
    previsao_gerada_em: datetime | None
    classificado_em: datetime


class Lote(BaseModel):
    eventos: list[Evento] = Field(min_length=1)


class ResultadoLote(BaseModel):
    resultados: list[Resultado]
