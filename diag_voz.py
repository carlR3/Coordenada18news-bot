"""Prueba temporal: ¿qué voces de Microsoft responden desde GitHub?"""
import asyncio
import edge_tts
from importlib.metadata import version

print("edge-tts", version("edge-tts"))


async def probar(voz, texto, boundary="WordBoundary"):
    try:
        com = edge_tts.Communicate(texto, voz, boundary=boundary)
        n, marcas = 0, 0
        async for ch in com.stream():
            if ch["type"] == "audio":
                n += len(ch["data"])
            else:
                marcas += 1
        print(f"OK   {voz} ({boundary}): {n} bytes, {marcas} marcas")
    except Exception as e:  # noqa: BLE001
        print(f"FALLA {voz} ({boundary}): {type(e).__name__}: {str(e)[:140]}")


async def main():
    try:
        voces = await edge_tts.list_voices()
        nombres = {v["ShortName"] for v in voces}
        print("voces en la lista:", len(voces), "| Andrew Multilingual:", "en-US-AndrewMultilingualNeural" in nombres,
              "| Andrew:", "en-US-AndrewNeural" in nombres)
    except Exception as e:  # noqa: BLE001
        print("lista de voces FALLA:", type(e).__name__, str(e)[:140])
    await probar("es-DO-EmilioNeural", "Hola, esto es una prueba de la voz.")
    await probar("en-US-AndrewMultilingualNeural", "Hello, this is a voice test.")
    await probar("en-US-AndrewMultilingualNeural", "Hello, this is a voice test.", "SentenceBoundary")
    await probar("en-US-AndrewNeural", "Hello, this is a voice test.")
    await probar("en-US-GuyNeural", "Hello, this is a voice test.")

asyncio.run(main())
