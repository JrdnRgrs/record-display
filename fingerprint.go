// Read up to one 12-second mono s16le window. No audio files or network access.
package main

import (
	"encoding/binary"
	"encoding/json"
	"io"
	"log"
	"os"
	"record-display/thirdparty/signature"
)

func main() {
	raw, err := io.ReadAll(io.LimitReader(os.Stdin, 384000))
	if err != nil || len(raw) < 32000 || len(raw)%2 != 0 {
		log.Fatal("expected 1-12 seconds of PCM")
	}
	samples := make([]int16, len(raw)/2)
	for i := range samples {
		samples[i] = int16(binary.LittleEndian.Uint16(raw[i*2:]))
	}
	g := signature.NewSignatureGenerator()
	g.MaxPeaks = 100000 // use the full window even for dense recordings
	g.FeedInput(samples)
	s := g.GetNextSignature()
	if s == nil {
		log.Fatal("no signature")
	}
	if err := json.NewEncoder(os.Stdout).Encode(map[string]any{
		"uri": s.EncodeToURI(), "samplems": s.NumberSamples / 16, "peaks": s.TotalPeaks(),
	}); err != nil {
		log.Fatal(err)
	}
}
