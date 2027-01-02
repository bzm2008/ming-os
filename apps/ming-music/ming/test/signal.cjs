// Unpitched sequence-free 440 Hz calibration signal at low amplitude, mono PCM.
function signal(seconds=8) {
  const rate=22050
  const n=rate*seconds
  const out=Buffer.alloc(44+2*n)
  out.write('RIFF')
  out.writeUInt32LE(out.length-8,4)
  out.write('WAVEfmt ',8)
  out.writeUInt32LE(16,16)
  out.writeUInt16LE(1,20)
  out.writeUInt16LE(1,22)
  out.writeUInt32LE(rate,24)
  out.writeUInt32LE(rate*2,28)
  out.writeUInt16LE(2,32)
  out.writeUInt16LE(16,34)
  out.write('data',36)
  out.writeUInt32LE(n*2,40)
  for(let i=0;i<n;i++) out.writeInt16LE(Math.round(250*Math.sin(2*Math.PI*440*i/rate)*Math.min(1,i/500,(n-i)/500)),44+2*i)
  return out
}
module.exports = signal
